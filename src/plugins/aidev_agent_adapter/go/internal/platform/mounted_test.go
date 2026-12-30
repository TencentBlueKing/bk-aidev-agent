package platform

import (
	"context"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func MountedFixture(t *testing.T) (Config, Snapshot, func(bool) (Config, Snapshot)) {
	t.Helper()
	cl, first := mountedClient(t)
	c := &cl.c
	return *c, first, func(changed bool) (Config, Snapshot) {
		c.Generation++
		c.Native["test_generation"] = c.Generation
		snap, e := cl.Sync(context.Background())
		must(t, e)
		if changed {
			snap.skillKey = "changed"
		}
		return *c, snap
	}
}
func mountedClient(t *testing.T) (*Client, Snapshot) {
	t.Helper()
	t.Setenv("AIDEV_ENGINE_UID", "")
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["runtime_mcp"] = true
		data["resources"] = []object{}
		respond(w, data)
	})
	c := &cl.c
	c.Engine = "openclaw"
	c.Source = "agent_info"
	c.Mounted = true
	c.mountBase = filepath.Dir(c.Root)
	c.Revision = strings.Repeat("a", 64)
	c.Generation = 1
	c.Version = "v1"
	c.Timeout = 10
	c.EngineEnv = map[string]string{}
	c.Native = object{"agents": object{"entries": object{"other": object{"cwd": "old"}}, "list": []any{object{}}}}
	must(t, os.Mkdir(c.mount("workspace"), 0700))
	first, err := cl.Sync(context.Background())
	must(t, err)
	return cl, first
}

func TestMountedOpenClawPreservesWorkspaceAndOwner(t *testing.T) {
	c, s, next := MountedFixture(t)
	must(t, os.Mkdir(filepath.Join(c.AgentDir(), "plugins"), 0700))
	must(t, os.WriteFile(filepath.Join(c.AgentDir(), "plugins", "user"), []byte("keep"), 0600))
	before, err := os.Stat(c.AgentDir())
	must(t, err)
	work, err := c.Workspace(s)
	must(t, err)
	must(t, os.WriteFile(filepath.Join(work, "user"), []byte("keep"), 0600))
	must(t, os.WriteFile(filepath.Join(c.AgentDir(), "extra"), []byte("keep"), 0600))
	cfg, err := readProfile(c.AgentDir(), "openclaw.json")
	must(t, err)
	agents := cfg["agents"].(object)
	for _, row := range []object{agents["defaults"].(object), agents["entries"].(object)["other"].(object), agents["list"].([]any)[0].(object)} {
		if row["cwd"] != work || row["workspace"] != c.AgentDir() {
			t.Fatal("wrong mounted paths")
		}
	}
	_, updated := next(false)
	after, err := os.Stat(c.AgentDir())
	must(t, err)
	if !os.SameFile(before, after) || updated.Revision == s.Revision {
		t.Fatal("inode replaced or stale revision")
	}
	for _, p := range []string{filepath.Join(c.AgentDir(), "plugins", "user"), filepath.Join(work, "user"), filepath.Join(c.AgentDir(), "extra")} {
		data, e := os.ReadFile(p)
		if e != nil || string(data) != "keep" {
			t.Fatal("unmanaged file changed")
		}
	}
	live, proxy, err := updated.StartProxy(context.Background())
	must(t, err)
	defer proxy.Close()
	if live.Environment["OPENCLAW_STATE_DIR"] != c.mount(".storage/user/state") {
		t.Fatal("state path")
	}
	for _, name := range []string{"openclaw.json", "mcp.json", "manifest.json"} {
		data, e := os.ReadFile(filepath.Join(c.AgentDir(), name))
		if e != nil || !json.Valid(data) || strings.Contains(string(data), proxy.key) {
			t.Fatal("invalid mounted file")
		}
	}
	mcp, err := readProfile(c.AgentDir(), "mcp.json")
	must(t, err)
	endpoint := section(section(mcp, "mcpServers"), builtinName)["url"]
	if url, ok := endpoint.(string); !ok || !strings.HasPrefix(url, "http://"+proxy.host+"/mcp/") {
		t.Fatal("inactive MCP route")
	}
	c.Agent = "other"
	if c.publish(s.Revision) == nil {
		t.Fatal("accepted wrong owner")
	}
}

func TestMountedPublishRollsBackOnActivationFailure(t *testing.T) {
	c, first, next := MountedFixture(t)
	_, second := next(false)
	must(t, os.Remove(filepath.Join(c.Root, "current")))
	must(t, os.Mkdir(filepath.Join(c.Root, "current"), 0700))
	if c.publish(first.Revision) == nil {
		t.Fatal("accepted activation failure")
	}
	manifest, e := readProfile(c.AgentDir(), "manifest.json")
	if e != nil || manifest["revision"] != second.Revision {
		t.Fatal("partial publication")
	}
}

func TestMountedRejectsSymlinksAndInvalidUID(t *testing.T) {
	c, s, _ := MountedFixture(t)
	must(t, os.Symlink(c.Root, filepath.Join(c.AgentDir(), "plugins")))
	if c.publish(s.Revision) == nil {
		t.Fatal("accepted managed link")
	}
	must(t, os.MkdirAll(c.mount(".storage"), 0700))
	must(t, os.Symlink(c.Root, c.mount(".storage/user")))
	if _, err := c.stateDir(); err == nil {
		t.Fatal("accepted state link")
	}
	t.Setenv("AIDEV_ENGINE_UID", "0")
	if c.Supported() {
		t.Fatal("unisolated execution")
	}
}

func TestMountedSessionBoundaries(t *testing.T) {
	c, s, _ := MountedFixture(t)
	work, err := c.Workspace(s)
	must(t, err)
	for _, bad := range []string{"", "..", "a..b", "user/name", "-bad", strings.Repeat("a", 65)} {
		if _, err = c.SessionDir(work, bad); err == nil {
			t.Fatal("accepted invalid session")
		}
	}
	a, err := c.SessionDir(work, "one")
	must(t, err)
	b, err := c.SessionDir(work, "two:0")
	must(t, err)
	if a == b || a == work || b != c.mount(".storage/session/two:0") {
		t.Fatal("wrong session path")
	}
	must(t, os.Symlink(a, filepath.Join(filepath.Dir(a), "link")))
	if _, err = c.SessionDir(work, "link"); err == nil {
		t.Fatal("cross-session link accepted")
	}
}
func TestFrameworkPromptScopesAndContent(t *testing.T) {
	s := Snapshot{framework: "guide\npath={session_dir}"}
	c := Config{Mounted: true}
	if s.FrameworkPrompt(c, "one") != "guide\npath=one" || s.FrameworkPrompt(Config{}, "two") != "guide" {
		t.Fatal("incorrect rendering")
	}
	disabled := false
	if s.FrameworkPrompt(Config{IncludePrompt: &disabled}, "one") != "" {
		t.Fatal("disabled prompt")
	}
	first := object{"role": "developer", "content": []any{object{"type": "text", "text": "original"}}}
	applyFramework(object{"messages": []any{first}}, "prefix")
	blocks := first["content"].([]any)
	if len(blocks) != 2 || blocks[0].(object)["text"] != "prefix" || blocks[1].(object)["text"] != "original" {
		t.Fatal("content changed")
	}
}

func TestFrameworkPromptNotCarriedAcrossTurns(t *testing.T) {
	received := make(chan string, 2)
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		var body object
		if json.NewDecoder(r.Body).Decode(&body) != nil {
			t.Error("bad request")
			return
		}
		received <- body["messages"].([]any)[0].(object)["content"].(string)
		w.Write([]byte(`{"choices":[]}`))
	})
	p, url, key := startLocal(t, s)
	for _, name := range []string{"first", "second"} {
		p.BindTurn(name, "", "path="+name)
		if post(t, url, key, name, sample).StatusCode != 200 {
			t.Fatal("model error")
		}
		if got := <-received; got != "path="+name {
			t.Fatal("stale prompt")
		}
		must(t, p.EndPrompt())
		if post(t, url, key, name, sample).StatusCode != 403 {
			t.Fatal("unexpected idle access")
		}
	}
}

func TestMountedLegacyMigrationRequiresExactLink(t *testing.T) {
	c, s, _ := MountedFixture(t)
	legacy := filepath.Join(c.AgentDir(), ".revisions")
	must(t, os.Mkdir(legacy, 0700))
	if c.publish(s.Revision) == nil {
		t.Fatal("removed unknown layout")
	}
	must(t, os.Symlink(".revisions/current/AGENTS.md", filepath.Join(c.AgentDir(), "AGENTS.md")))
	must(t, os.Symlink(".revisions/current/other", filepath.Join(c.AgentDir(), "plugins")))
	if c.publish(s.Revision) == nil {
		t.Fatal("accepted unexpected legacy link")
	}
	must(t, os.Remove(filepath.Join(c.AgentDir(), "plugins")))
	must(t, c.publish(s.Revision))
	if _, e := os.Lstat(legacy); !os.IsNotExist(e) {
		t.Fatal("legacy directory remains")
	}
}
