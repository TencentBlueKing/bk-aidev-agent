//go:build cgo

package platform

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/protocol"
)

func TestLinuxMigrationSQLite(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated root")
	}
	cl, s := mountedClient(t)
	c := cl.c
	dir := filepath.Join(c.Root, "journal")
	old, e := journal.Open(dir, c.Identity())
	must(t, e)
	_, e = old.Claim("run", "thread", "fp")
	must(t, e)
	must(t, old.SeedSession("thread", "sid"))
	must(t, old.Append("run", []protocol.Event{{"type": "RUN_FINISHED"}}, true))
	must(t, old.Close())
	for _, root := range []string{c.Root, c.AgentDir()} {
		must(t, filepath.Walk(root, func(p string, st os.FileInfo, e error) error {
			if e != nil {
				return e
			}
			if st.Mode()&os.ModeSymlink != 0 {
				return nil
			}
			return os.Chown(p, 1000, 1000)
		}))
	}
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	for _, path := range []string{filepath.Dir(c.mountBase), c.mountBase} {
		must(t, isolation.Traversable(path))
	}
	for i := 0; i < 2; i++ {
		current, e := cl.Sync(context.Background())
		must(t, e)
		if current.Revision != s.Revision {
			t.Fatal("unexpected revision")
		}
		j, e := journal.Open(dir, c.Identity())
		must(t, e)
		rows, e := j.Replay("run", 1)
		must(t, e)
		sid, e := j.RemoteSession("thread")
		must(t, e)
		if len(rows) != 1 || rows[0].Sequence != 2 || rows[0].Event["type"] != "RUN_FINISHED" || sid != "sid" {
			t.Fatal("history lost")
		}
		must(t, j.Close())
	}
	for _, name := range []string{filepath.Join(dir, "events.sqlite3"), filepath.Join(dir, ".journal.lock"), filepath.Join(s.Path, "manifest.json")} {
		st, e := os.Stat(name)
		must(t, e)
		if st.Sys().(*syscall.Stat_t).Uid != 0 || st.Mode().Perm() != 0600 {
			t.Fatal("private file exposed")
		}
	}
	cmd := exec.Command("/bin/sh", "-ec", `ls "$AGENT"; test -r "$AGENT/openclaw.json"; test ! -w "$AGENT/openclaw.json"; test ! -r "$DB"; test ! -w "$DB"`)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "AGENT=" + c.AgentDir(), "DB=" + filepath.Join(dir, "events.sqlite3")}
	must(t, isolation.Restrict(cmd))
	must(t, cmd.Run())
}
