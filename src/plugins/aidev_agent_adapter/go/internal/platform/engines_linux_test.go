package platform

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"

	"aidev/adapter/internal/isolation"
)

func TestLinuxMountedEngineProfiles(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated Linux root")
	}
	t.Setenv("AIDEV_ENGINE_UID", "12345")
	t.Setenv("AIDEV_ENGINE_GID", "12346")
	for _, engine := range []string{"opencode", "pi", "hermes"} {
		t.Run(engine, func(t *testing.T) {
			c, s, _ := MountedEngine(t, engine)
			for _, path := range []string{filepath.Dir(c.mountBase), c.mountBase} {
				must(t, isolation.Traversable(path))
			}
			live, p, e := s.StartProxy(context.Background())
			must(t, e)
			defer p.Close()
			code := `set -eu
test "$(id -u)" = 12345
test "$(id -g)" = 12346
test ! -r "$RUNTIME/owner.json"
test ! -w "$RUNTIME"
ls "$RUNTIME" >/dev/null
test ! -r "$SOURCE/manifest.json"
test -r "$RUNTIME/manifest.json"
touch "$TMPDIR/cache" "$XDG_CACHE_HOME/cache"
case "$ENGINE" in
opencode)
 test -r "$OPENCODE_CONFIG" && test ! -w "$OPENCODE_CONFIG" || exit 11
 touch "$XDG_DATA_HOME/data"
 ;;
pi)
 test -r "$PI_CODING_AGENT_DIR/models.json"
 test ! -w "$PI_CODING_AGENT_DIR/models.json"
 test -r "$RUNTIME/AGENTS.md"
 test -r "$AIDEV_PI_MCP_CONFIG"
 ;;
hermes)
 test -r "$HERMES_HOME/config.yaml"
 test ! -w "$HERMES_HOME/config.yaml"
 test -r "$HERMES_HOME/plugins/aidev-observe/__init__.py"
 test -w "$AIDEV_HERMES_OBSERVER_SOCKET"
 touch "$HERMES_HOME/state.db"
 ;;
esac`
			cmd := exec.Command("/bin/sh", "-c", code)
			cmd.Env = []string{"PATH=/usr/bin:/bin", "RUNTIME=" + c.AgentDir(), "SOURCE=" + s.Path, "ENGINE=" + engine}
			for k, v := range live.Environment {
				cmd.Env = append(cmd.Env, k+"="+v)
			}
			must(t, isolation.Restrict(cmd))
			must(t, cmd.Run())
		})
	}
}

func TestLinuxMountedLinkedPermissions(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated Linux root")
	}
	c, s, _ := MountedFixture(t)
	root := linkImage(t, c)
	t.Setenv("AIDEV_ENGINE_UID", "12345")
	t.Setenv("AIDEV_ENGINE_GID", "12346")
	for _, path := range []string{filepath.Dir(c.mountBase), c.mountBase} {
		must(t, isolation.Traversable(path))
	}
	must(t, c.publish(s.Revision))
	must(t, c.publish(s.Revision))
	cmd := exec.Command("/bin/sh", "-ec", `
 test "$(id -u)" = 12345
 test -r "$AGENT/openclaw.json"
 test -r "$AGENT/SOUL.md"
 test ! -w "$AGENT/openclaw.json"
 test ! -w "$AGENT"
 test ! -w "$PARENT"
 test ! -r "$PARENT/owner.json"
 test ! -r "$SOURCE/manifest.json"`)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "AGENT=" + c.AgentDir(), "PARENT=" + root, "SOURCE=" + s.Path}
	must(t, isolation.Restrict(cmd))
	must(t, cmd.Run())
}

func TestLinuxReadOnlyStorage(t *testing.T) {
	base := os.Getenv("ADAPTER_TEST_RO_MOUNT")
	if base == "" || os.Geteuid() != 0 {
		t.Skip("requires an isolated read-only storage mount")
	}
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	c := Config{Mounted: true, Ephemeral: true, Source: "agent_info", Root: t.TempDir(), mountBase: base}
	for _, path := range []string{".storage", ".storage/session", ".storage/user"} {
		must(t, isolation.PrepareVolumeParent(c.mount(path)))
	}
	session, e := c.SessionDir("", "thread")
	must(t, e)
	state, e := c.stateDir()
	must(t, e)
	if session != filepath.Join(c.Root, "sessions", "thread") || state != filepath.Join(c.Root, "openclaw-user", "state") {
		t.Fatal("not isolated")
	}
	c.Ephemeral = false
	if _, e = c.SessionDir("", "thread"); e == nil {
		t.Fatal("persistent storage silently redirected")
	}
}

func TestLinuxMigration(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated root")
	}
	cl, s := mountedClient(t)
	c := cl.c
	root := linkImage(t, c)
	must(t, c.publish(s.Revision))
	for _, base := range []string{root, c.Root} {
		must(t, filepath.Walk(base, func(path string, st os.FileInfo, err error) error {
			if err != nil {
				return err
			}
			if st.Mode()&os.ModeSymlink != 0 {
				return nil
			}
			return os.Chown(path, 1000, 1000)
		}))
	}
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	for _, path := range []string{filepath.Dir(c.mountBase), c.mountBase} {
		must(t, isolation.Traversable(path))
	}
	unknown := exec.Command("/bin/sleep", "30")
	unknown.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Credential: &syscall.Credential{Uid: 1000, Gid: 1000}}
	must(t, unknown.Start())
	defer func() { unknown.Process.Kill(); unknown.Wait() }()
	if c.PrepareMigration(nil) == nil || unknown.Process.Signal(syscall.Signal(0)) != nil {
		t.Fatal("unverified writer")
	}
	st, e := os.Stat(c.Root)
	must(t, e)
	if st.Sys().(*syscall.Stat_t).Uid != 1000 {
		t.Fatal("early reclaim")
	}
	failed := &isolation.Handoff{PID: unknown.Process.Pid, Stop: func() error { return syscall.EPERM }}
	if c.PrepareMigration(failed) == nil {
		t.Fatal("unconfirmed stop")
	}
	in := &isolation.Handoff{PID: unknown.Process.Pid, Stop: func() error { unknown.Process.Kill(); return unknown.Wait() }}
	must(t, c.PrepareMigration(in))
	if in.Stop != nil {
		t.Fatal("old group not retired")
	}

	for i := 0; i < 2; i++ {
		again, err := cl.Sync(context.Background())
		must(t, err)
		if again.Revision != s.Revision {
			t.Fatal("unexpected change")
		}
	}
	for _, base := range []string{root, c.Root} {
		st, e = os.Stat(filepath.Join(base, "owner.json"))
		must(t, e)
		if st.Sys().(*syscall.Stat_t).Uid != 0 || st.Mode().Perm() != 0600 {
			t.Fatal("owner not reclaimed")
		}
	}
	cmd := exec.Command("/bin/sh", "-ec", `ls "$AGENT"; test -r "$AGENT/openclaw.json"; test ! -w "$AGENT/openclaw.json"; test ! -r "$PRIVATE/owner.json"; test ! -w "$PRIVATE/owner.json"`)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "AGENT=" + c.AgentDir(), "PRIVATE=" + c.Root}
	must(t, isolation.Restrict(cmd))
	must(t, cmd.Run())
	cl.c.Generation++
	changed, err := cl.Sync(context.Background())
	must(t, err)
	if changed.Revision == s.Revision {
		t.Fatal("revision not changed")
	}
}

func TestLinuxMigrationPreservesRejectedVolume(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated root")
	}
	for _, mode := range []string{"foreign", "hardlink", "content", "identity", "locked", "journal-lock", "journal-link"} {
		t.Run(mode, func(t *testing.T) {
			cl, s := mountedClient(t)
			path := filepath.Join(s.Path, "manifest.json")
			switch mode {
			case "foreign":
				must(t, os.Chown(path, 999, 999))
			case "hardlink":
				must(t, os.Link(path, filepath.Join(cl.c.Root, "other")))
			case "content":
				must(t, os.WriteFile(path, []byte("{}"), 0600))
			case "identity":
				must(t, os.WriteFile(filepath.Join(cl.c.Root, "owner.json"), []byte("{}"), 0600))
			case "journal-lock", "journal-link":
				dir := filepath.Join(cl.c.Root, "journal")
				must(t, os.Mkdir(dir, 0700))
				l, e := os.Create(filepath.Join(dir, ".journal.lock"))
				must(t, e)
				defer l.Close()
				if mode == "journal-lock" {
					must(t, syscall.Flock(int(l.Fd()), syscall.LOCK_EX))
				} else {
					must(t, os.Link(path, filepath.Join(dir, "events.sqlite3")))
				}
			case "locked":
				l, e := lockRoot(cl.c.Root, cl.c.Identity())
				must(t, e)
				defer l.Close()
			}
			must(t, os.Chown(s.Path, 1000, 1000))
			t.Setenv("AIDEV_ENGINE_UID", "1000")
			if _, e := cl.Sync(context.Background()); e == nil {
				t.Fatal("unsafe migration")
			}
			st, e := os.Stat(s.Path)
			must(t, e)
			link, e := os.Readlink(filepath.Join(cl.c.Root, "current"))
			must(t, e)
			if link != s.Revision || st.Sys().(*syscall.Stat_t).Uid != 1000 {
				t.Fatal("changed rejected snapshot")
			}
		})
	}
}
