package entry

import (
	"aidev/adapter/internal/runner"
	"context"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestRestartEnvPreservesOriginalAndFiltersOldGrants(t *testing.T) {
	original := []string{`AIDEV_ADAPTER_CONFIG={"unknown":1234567890123456789,"version":"v1","engine_env":{"AIDEV_MCP_OLD":"stale"}}`, "CHANNEL_RUNNER_TICKET=keep", "AIDEV_ACCESS_TOKEN=old", "AIDEV_RELOAD_PROOF=obsolete", "AIDEV_TARGET_ADAPTER_VERSION=gone", "PYTHONPATH=gone", "AIDEV_NATIVE_CREDENTIAL_VERSION=2", "AIDEV_STARTUP_PROGRESS_TICKET=old", "AIDEV_STARTUP_TRACEPARENT=old", "AIDEV_STARTUP_PROGRESS_URL=old", "AIDEV_STARTUP_TRACESTATE=old"}
	c := config{Version: "v2", Generation: 4, Revision: "rev", EngineEnv: map[string]string{"AIDEV_MCP_OLD": "stale", "AIDEV_ACCESS_TOKEN": "old", "keep": "ok"}}
	result, err := restartEnv(original, c, "current", 7, "proof")
	if err != nil {
		t.Fatal(err)
	}
	values := map[string]string{}
	for _, pair := range result {
		k, v, _ := strings.Cut(pair, "=")
		if _, ok := values[k]; ok {
			t.Fatal("duplicate key")
		}
		values[k] = v
	}
	if len(values) != 5 || values["CHANNEL_RUNNER_TICKET"] != "keep" || values["AIDEV_RELOAD_PROOF"] != "proof" || values["AIDEV_ACCESS_TOKEN"] != "current" || values["AIDEV_NATIVE_CREDENTIAL_VERSION"] != "7" {
		t.Fatal("wrong restart grants")
	}
	var raw map[string]json.RawMessage
	if json.Unmarshal([]byte(values["AIDEV_ADAPTER_CONFIG"]), &raw) != nil || string(raw["unknown"]) != "1234567890123456789" || string(raw["generation"]) != "4" || string(raw["engine_env"]) != `{"keep":"ok"}` || string(raw["version"]) != `"v2"` {
		t.Fatal("wrong profile")
	}
}
func TestRestartEnvRejectsIncompleteProfile(t *testing.T) {
	for _, profile := range []string{"null", "[]", "{"} {
		if _, err := restartEnv([]string{"AIDEV_ADAPTER_CONFIG=" + profile}, config{}, "token", 0, ""); err == nil {
			t.Fatal("missing profile")
		}
	}
}

func TestConfigureUpgradeRequiresInstalledNativeEntry(t *testing.T) {
	t.Setenv("AIDEV_ACCESS_TOKEN", "test-only")
	t.Setenv("AIDEV_NATIVE_CREDENTIAL_VERSION", "9")
	for _, test := range []struct{ python, path string }{{"python", ""}, {"/usr/bin/python", "config.json"}, {"/usr/bin/python", ""}} {
		t.Setenv("AIDEV_NATIVE_PYTHON", test.python)
		var s runner.Settings
		configureUpgrade(&s, test.path)
		if s.PrepareUpgrade != nil || s.InitialToken != "" || s.CredentialVersion != 0 {
			t.Fatal("upgrade enabled outside installed launcher")
		}
	}
}

func TestHermesCapabilityRequiresNativeTarget(t *testing.T) {
	dir := t.TempDir()
	executable := filepath.Join(dir, "adapter")
	manifest := filepath.Join(dir, "manifest.json")
	for _, tc := range []struct {
		raw string
		ok  bool
	}{{"{}", false}, {`{"hermes_handoff":true}`, false}, {`{"hermes_handoff":2}`, false}, {`{"hermes_handoff":1}`, true}} {
		if e := os.WriteFile(manifest, []byte(tc.raw), 0600); e != nil {
			t.Fatal(e)
		}
		if supportsHermes(executable) {
			t.Fatal("accepted missing command")
		}
		if e := os.WriteFile(executable, []byte("fixture"), 0700); e != nil {
			t.Fatal(e)
		}
		if supportsHermes(executable) != tc.ok {
			t.Fatal(tc)
		}
		if e := os.Remove(executable); e != nil {
			t.Fatal(e)
		}
	}
}

func TestInstallerCancellationClosesDescendantPipe(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	r, w, e := os.Pipe()
	requireExec(t, e)
	defer r.Close()
	defer w.Close()
	cmd := exec.Command("/bin/sh", "-c", "sleep 15 & echo x; wait")
	cmd.Stdout = w
	done := make(chan error, 1)
	go func() { done <- runInstaller(ctx, cmd) }()
	requireExec(t, r.SetReadDeadline(time.Now().Add(4*time.Second)))
	var buf [2]byte
	_, e = io.ReadFull(r, buf[:])
	requireExec(t, e)
	cancel()
	if <-done != context.Canceled {
		t.Fatal("installer not cancelled")
	}
	w.Close()
	if _, e = r.Read(buf[:]); e != io.EOF {
		t.Fatal("descendant retained pipe", e)
	}
}
