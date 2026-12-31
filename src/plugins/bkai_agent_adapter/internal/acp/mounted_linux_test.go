package acp

import (
	"context"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/platform"
)

func TestLinuxMountedCommands(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated Linux root")
	}
	t.Setenv("AIDEV_ENGINE_UID", "12345")
	t.Setenv("AIDEV_ENGINE_GID", "12346")
	t.Setenv("CHANNEL_RUNNER_TICKET", "test-only")
	for _, engine := range []string{"hermes", "opencode", "pi"} {
		t.Run(engine, func(t *testing.T) {
			root := t.TempDir()
			for _, dir := range []string{filepath.Dir(root), root} {
				if e := isolation.Traversable(dir); e != nil {
					t.Fatal(e)
				}
			}
			c := platform.Config{Engine: engine, Source: "agent_info", Mounted: true, Version: "draft", Root: root, Command: []string{"/bin/sh", "-ec", `
 test "$(id -u)" = 12345
 test "$(id -G)" = 12346
 test -z "$CHANNEL_RUNNER_TICKET"
 test -w "$HOME"
 while [ "$#" -gt 0 ]; do
 if [ "$1" = "--session-dir" ]; then touch "$2/data.jsonl"; break;fi
 shift
 done`, "engine"}}
			s := platform.Snapshot{Environment: map[string]string{"PI_CODING_AGENT_DIR": root}}
			cmd, e := engineCommand(c, s, root)
			if e != nil {
				t.Fatal(e)
			}
			if e = cmd.Run(); e != nil {
				t.Fatal(e)
			}
			if engine == "pi" && !ExistingPiSession(root, filepath.Join(piSessions(root), "data.jsonl")) {
				t.Fatal("missing new session file")
			}
		})
	}
}
func TestLinuxHermesGatewayAndRefreshUID(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated Linux root")
	}
	t.Setenv("AIDEV_ENGINE_UID", "12345")
	t.Setenv("AIDEV_ENGINE_GID", "12346")
	c, s := hermesSetup(t, "ok")
	c.Mounted = true
	c.Source = "agent_info"
	c.Version = "draft"
	if err := isolation.Traversable(filepath.Dir(c.Root)); err != nil {
		t.Fatal(err)
	}
	if err := isolation.Traversable(c.Root); err != nil {
		t.Fatal(err)
	}
	home := filepath.Join(c.Root, "h")
	if err := os.Mkdir(home, 0700); err != nil {
		t.Fatal(err)
	}
	if err := isolation.Writable(home); err != nil {
		t.Fatal(err)
	}
	s.Environment["HERMES_HOME"] = home
	if err := os.WriteFile(filepath.Join(home, "state.db"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	cmd, err := engineCommand(c, s, c.Root)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	gateway, err := launchHermes(ctx, cmd, home, c.HermesGateway)
	if err != nil {
		t.Fatal(err)
	}
	defer gateway.close()
	for _, name := range []string{"refreshed", "gateway.sock"} {
		st, e := os.Lstat(filepath.Join(home, name))
		if e != nil || st.Sys().(*syscall.Stat_t).Uid != 12345 {
			t.Fatal("privileged helper")
		}
	}
}
