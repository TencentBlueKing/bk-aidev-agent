package platform

import (
	"context"
	"net/http"
	"os"
	"path/filepath"
	"testing"
)

func MountedEngine(t *testing.T, engine string) (Config, Snapshot, *Client) {
	t.Helper()
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) { respond(w, basic()) })
	cl.c.Mounted = true
	cl.c.Source = "agent_info"
	cl.c.Engine = engine
	cl.c.Version = "v1"
	cl.c.mountBase = filepath.Dir(cl.c.Root)
	must(t, os.Mkdir(cl.c.mount("workspace"), 0700))
	snapshot, err := cl.Sync(context.Background())
	must(t, err)
	return cl.c, snapshot, cl
}

func TestMountedEnginePublication(t *testing.T) {
	for engine, name := range map[string]string{"opencode": "opencode.json", "pi": "models.json", "hermes": "config.yaml"} {
		t.Run(engine, func(t *testing.T) {
			c, s, cl := MountedEngine(t, engine)
			if c.StateRoot() != c.mount(".storage/user") || c.AgentDir() != filepath.Join(c.Root, "runtime") {
				t.Fatal("wrong layout")
			}
			before, e := os.Stat(c.AgentDir())
			must(t, e)
			note := filepath.Join(c.AgentDir(), "user.txt")
			must(t, os.WriteFile(note, []byte("keep"), 0600))
			if _, e = readProfile(c.AgentDir(), name); e != nil {
				t.Fatal(e)
			}
			prompt := "AGENTS.md"
			if engine == "hermes" {
				prompt = "SOUL.md"
			}
			cl.c.IncludePrompt = new(bool)
			updated, e := cl.Sync(context.Background())
			must(t, e)
			if _, e = os.Stat(filepath.Join(c.AgentDir(), prompt)); !os.IsNotExist(e) {
				t.Fatal("stale prompt")
			}
			if updated.Revision == s.Revision {
				t.Fatal("stale snapshot")
			}
			must(t, cl.Restore(context.Background(), s))
			b, e := os.ReadFile(filepath.Join(c.AgentDir(), prompt))
			must(t, e)
			if string(b) != "A\n\nB" {
				t.Fatal("missing restored prompt")
			}
			after, e := os.Stat(c.AgentDir())
			must(t, e)
			if !os.SameFile(before, after) {
				t.Fatal("runtime root replaced")
			}
			b, e = os.ReadFile(note)
			must(t, e)
			if string(b) != "keep" {
				t.Fatal("changed unmanaged files")
			}
		})
	}
}

func TestMountedDraftAndEphemeralRemainLocal(t *testing.T) {
	for _, engine := range []string{"opencode", "pi", "hermes"} {
		t.Run(engine, func(t *testing.T) {
			_, _, cl := MountedEngine(t, engine)
			for _, draft := range []bool{true, false} {
				cl.c.Version = "v1"
				if draft {
					cl.c.Version = "draft"
				}
				cl.c.Ephemeral = !draft
				if cl.c.Persistent() || cl.c.StateRoot() != cl.c.Root {
					t.Fatal("unexpected persistent state")
				}
				s, err := cl.Sync(context.Background())
				must(t, err)
				_, p, err := s.StartProxy(context.Background())
				must(t, err)
				p.Close()
				if _, err = os.Stat(cl.c.mount(".storage/user")); !os.IsNotExist(err) {
					t.Fatal("created persistent volume")
				}
			}
		})
	}
}

func TestMountedEngineRefusesLinkedUserVolume(t *testing.T) {
	for _, engine := range []string{"opencode", "pi", "hermes"} {
		t.Run(engine, func(t *testing.T) {
			c, s, _ := MountedEngine(t, engine)
			must(t, os.Mkdir(c.mount(".storage"), 0700))
			must(t, os.Symlink(c.Root, c.StateRoot()))
			if _, p, e := s.StartProxy(context.Background()); e == nil {
				p.Close()
				t.Fatal("followed user link")
			}
		})
	}
}

func TestHermesCleanupDoesNotFollowReplacedParent(t *testing.T) {
	_, s, _ := MountedEngine(t, "hermes")
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	dir := filepath.Join(live.Environment["HERMES_HOME"], "plugins")
	target, e := os.Readlink(filepath.Join(dir, "aidev-observe"))
	must(t, e)
	must(t, os.Rename(dir, dir+".old"))
	other := t.TempDir()
	foreign := filepath.Join(other, "aidev-observe")
	must(t, os.Symlink(target, foreign))
	must(t, os.Symlink(other, dir))
	if p.hermes.intact(s) {
		t.Fatal("accepted replaced parent")
	}
	p.hermes.release()
	p.hermes = nil
	if _, e = os.Lstat(foreign); e != nil {
		t.Fatal("removed unrelated link")
	}
}
