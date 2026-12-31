package entry

import (
	"aidev/adapter/internal/isolation"
	"context"
	"crypto/sha256"
	"debug/buildinfo"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"aidev/adapter/internal/runner"
)

func configureUpgrade(s *runner.Settings, path string) {
	executable, err := os.Executable()
	if err == nil {
		configureNativeUpgrade(s, path, executable)
	}
}
func configureNativeUpgrade(s *runner.Settings, path, executable string) {
	root := os.Getenv("AIDEV_ADAPTER_RELEASES")
	if path != "" || !filepath.IsAbs(root) {
		return
	}
	name := filepath.Base(executable)
	if name != "aidev-agent-adapter" && name != "aidev-openclaw-adapter" {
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
		timing := runner.InstallerTiming(ctx)
		if timing == nil {
			return nil, errors.New("missing upgrade context")
		}
		binary, err := stageRelease(ctx, root, target, executable, timing)
		if err != nil {
			return nil, err
		}
		timing.Handoff = os.Getenv("SANDBOX_ID") != ""
		timing.HermesHandoff = timing.Handoff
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
			return replaceExecutable(executable, binary, func() error { return syscall.Exec(executable, os.Args, env) })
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

// Releases are provisioned by the operator on a trusted read-only mount.
// Runner requests select a version, never a path, digest or download URL.
func stageRelease(ctx context.Context, root, target, live string, t *runner.UpgradeTiming) (string, error) {
	start := time.Now()
	t.Failure = "install"
	if target == "" || filepath.Base(target) != target || target == "." || target == ".." {
		return "", errors.New("invalid release")
	}
	name := filepath.Base(live)
	source := filepath.Join(root, target, name)
	st, e := os.Lstat(source)
	if e != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0022 != 0 || st.Size() > 256<<20 {
		return "", errors.New("invalid binary")
	}
	in, e := os.Open(source)
	if e != nil {
		return "", e
	}
	defer in.Close()
	dir, e := os.MkdirTemp(filepath.Dir(live), ".upgrade-")
	if e != nil {
		return "", e
	}
	t.Discard = func() { os.RemoveAll(dir) }
	binary := filepath.Join(dir, name)
	out, e := os.OpenFile(binary, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0700)
	if e != nil {
		return "", e
	}
	hash := sha256.New()
	n, e := io.Copy(io.MultiWriter(out, hash), in)
	if e == nil {
		e = out.Sync()
	}
	closeErr := out.Close()
	if e != nil || closeErr != nil || n != st.Size() {
		return "", errors.New("copy failed")
	}
	install := time.Since(start).Milliseconds()
	t.Install = &install
	start = time.Now()
	t.Failure = "verify"
	meta, e := os.Lstat(source + ".sha256")
	if e != nil || !meta.Mode().IsRegular() || meta.Size() > 66 || meta.Mode().Perm()&0022 != 0 {
		return "", errors.New("invalid checksum file")
	}
	digest, e := os.ReadFile(source + ".sha256")
	if e != nil || strings.TrimSpace(string(digest)) != fmt.Sprintf("%x", hash.Sum(nil)) {
		return "", errors.New("checksum mismatch")
	}
	if _, err := buildinfo.ReadFile(binary); err != nil {
		return "", errors.New("expected native Go executable")
	}
	cmd := exec.Command(binary, "--version")
	cmd.Env = []string{}
	var version strings.Builder
	cmd.Stdout = &version
	if runInstaller(ctx, cmd) != nil || strings.TrimSpace(version.String()) != name+" "+target {
		return "", errors.New("version mismatch")
	}
	verify := time.Since(start).Milliseconds()
	t.Verify = &verify
	t.Failure = ""
	return binary, nil
}

// Keep the previous inode available for manual rollback after successful exec.
func replaceExecutable(live, staged string, activate func() error) error {
	backup := live + ".previous"
	tmp := filepath.Join(filepath.Dir(staged), "previous")
	if err := os.Link(live, tmp); err != nil {
		return err
	}
	if err := os.Rename(tmp, backup); err != nil {
		return err
	}
	if err := os.Rename(staged, live); err != nil {
		return err
	}
	os.Remove(filepath.Dir(staged))
	err := activate()
	if rollback := os.Rename(backup, live); rollback != nil {
		return fmt.Errorf("activation failed: %v, rollback failed: %w", err, rollback)
	}
	return err
}
