package entry

import (
	"aidev/adapter/internal/isolation"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"aidev/adapter/internal/runner"
)

// Use the package adjacent to this executable, never PYTHONPATH, a shell,
// or a wheel URL supplied by the control frame.
const installScript = `import json, sys
sys.path.insert(0,sys.argv[1])
from aidev_agent_adapter.services.upgrade import _install, TIMINGS
metrics = {}
TIMINGS.set(metrics)
try:
    stage = _install(sys.argv[2], parent=sys.argv[3])
finally:
    print(json.dumps(metrics))
print(stage)`

// The generic Python handoff marker does not guarantee that a receiver
// consumes the additional Unix datagram descriptor. Require an explicit
// capability in the already verified target wheel.
func supportsHermes(binary string) bool {
	st, e := os.Lstat(binary)
	if e != nil || !st.Mode().IsRegular() || st.Mode()&0111 == 0 {
		return false
	}
	data, e := os.ReadFile(filepath.Join(filepath.Dir(binary), "manifest.json"))
	var manifest struct {
		Protocol int `json:"hermes_handoff"`
	}
	return e == nil && json.Unmarshal(data, &manifest) == nil && manifest.Protocol == 1
}

func configureUpgrade(s *runner.Settings, path string) {
	python := os.Getenv("AIDEV_NATIVE_PYTHON")
	executable, err := os.Executable()
	if path != "" || err != nil || !filepath.IsAbs(python) {
		return
	}
	native := filepath.Dir(executable)
	pkg := filepath.Dir(native)
	name := filepath.Base(executable)
	if filepath.Base(native) != "_native" || filepath.Base(pkg) != "aidev_agent_adapter" || (name != "aidev-agent-adapter" && name != "aidev-openclaw-adapter") {
		return
	}
	s.InitialToken = os.Getenv("AIDEV_ACCESS_TOKEN")
	s.ReloadProof = os.Getenv("AIDEV_RELOAD_PROOF")
	if v, err := strconv.ParseInt(os.Getenv("AIDEV_NATIVE_CREDENTIAL_VERSION"), 10, 64); err == nil && v > 0 {
		s.CredentialVersion = v
	}
	s.PrepareUpgrade = func(ctx context.Context, target string) (runner.Activate, error) {
		ctx, cancel := context.WithTimeout(ctx, 50*time.Second)
		defer cancel()
		parent, err := os.MkdirTemp("/tmp", "aidev-install-")
		if err != nil {
			return nil, err
		}
		keep := false
		defer func() {
			if !keep {
				os.RemoveAll(parent)
			}
		}()
		cmd := exec.Command(python, "-I", "-B", "-c", installScript, filepath.Dir(pkg), target, parent)
		cmd.Dir = native
		cmd.Env = []string{"PATH=/usr/bin:/bin", "AIDEV_ADAPTER_INDEX_URL=" + os.Getenv("AIDEV_ADAPTER_INDEX_URL"), "PIP_EXTRA_INDEX_URL=" + os.Getenv("PIP_EXTRA_INDEX_URL")}
		timing := runner.InstallerTiming(ctx)
		var buf bytes.Buffer
		cmd.Stdout = &buf
		err = runInstaller(ctx, cmd)
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		output := buf.Bytes()
		metrics, stage, ok := strings.Cut(string(output), "\n")
		if !ok || timing == nil || json.Unmarshal([]byte(metrics), timing) != nil {
			return nil, errors.New("invalid installer report")
		}
		stage = strings.TrimSpace(stage)
		if err != nil || !filepath.IsAbs(stage) || !strings.HasPrefix(filepath.Base(stage), "aidev-wheel-") {
			return nil, errors.New("native install failed")
		}
		keep = filepath.Dir(stage) == parent
		if keep {
			timing.Discard = func() { os.RemoveAll(parent) }
		}
		binary := filepath.Join(stage, "aidev_agent_adapter", "_native", name)
		marker, e := os.Stat(filepath.Join(stage, "aidev_agent_adapter", "packages", "handoff_v1.py"))
		timing.HermesHandoff = supportsHermes(binary)
		timing.Handoff = e == nil && marker.Mode().IsRegular() && os.Getenv("SANDBOX_ID") != ""
		return func(c config, token string, v int64, proof string, transfer *isolation.Handoff) error {
			env, err := restartEnv(os.Environ(), c, token, v, proof)
			if err != nil {
				return err
			}
			env = timing.RestartEnvironment(env)
			if transfer != nil {
				pair, release, e := transfer.Export(os.Getenv("SANDBOX_ID"))
				if e != nil {
					return e
				}
				defer release()
				env = append(env, pair)
			}
			if _, e := os.Lstat(filepath.Dir(binary)); os.IsNotExist(e) {
				if _, e = os.Stat(filepath.Join(stage, "aidev_agent_adapter", "cli.py")); e != nil {
					return e
				}
				return execPython(python, stage, env, "from aidev_agent_adapter.cli import main; main()")
			}
			return syscall.Exec(binary, append([]string{binary}, os.Args[1:]...), env)
		}, nil
	}
}

func restartEnv(current []string, c config, token string, v int64, proof string) ([]string, error) {
	var profile map[string]json.RawMessage
	var env []string
	for _, pair := range current {
		key, value, _ := strings.Cut(pair, "=")
		if strings.HasPrefix(key, "AIDEV_STARTUP_") || key == "AIDEV_UPGRADE_PREPARED_NS" || key == "AIDEV_UPGRADE_EXEC_NS" {
			continue
		}
		switch key {
		case "AIDEV_ADAPTER_CONFIG":
			if err := json.Unmarshal([]byte(value), &profile); err != nil {
				return nil, err
			}
		case "AIDEV_ACCESS_TOKEN", "AIDEV_RELOAD_PROOF", "AIDEV_TARGET_ADAPTER_VERSION", "AIDEV_NATIVE_CREDENTIAL_VERSION", "PYTHONPATH":
		default:
			env = append(env, pair)
		}
	}
	if profile == nil || token == "" {
		return nil, errors.New("missing restart profile")
	}
	if c.Revision != "" {
		profile["version"], _ = json.Marshal(c.Version)
		profile["generation"], _ = json.Marshal(c.Generation)
		profile["source_revision"], _ = json.Marshal(c.Revision)
	}
	if proof != "" {
		env = append(env, "AIDEV_RELOAD_PROOF="+proof)
		engine := map[string]string{}
		for k, val := range c.EngineEnv {
			if k != "AIDEV_ACCESS_TOKEN" && !strings.HasPrefix(k, "AIDEV_MCP_") {
				engine[k] = val
			}
		}
		profile["engine_env"], _ = json.Marshal(engine)
	}
	data, err := json.Marshal(profile)
	if err != nil {
		return nil, err
	}
	return append(env, "AIDEV_ADAPTER_CONFIG="+string(data), "AIDEV_ACCESS_TOKEN="+token, "AIDEV_NATIVE_CREDENTIAL_VERSION="+strconv.FormatInt(v, 10)), nil
}

func runInstaller(ctx context.Context, cmd *exec.Cmd) error {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	return isolation.RunGroup(ctx, cmd)
}
func execPython(python, stage string, env []string, program string) error {
	return syscall.Exec(python, []string{python, "-P", "-s", "-c", program, "serve", "--runner"}, append(env, "PYTHONPATH="+stage))
}
