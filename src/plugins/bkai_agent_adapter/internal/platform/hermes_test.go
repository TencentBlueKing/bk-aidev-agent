package platform

import (
	"aidev/adapter/internal/isolation"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

func HermesFixture(t *testing.T) (Config, Snapshot) {
	return hermesFixture(t, false)
}
func ManagedHermesFixture(t *testing.T) (Config, Snapshot) {
	return hermesFixture(t, true)
}
func hermesFixture(t *testing.T, short bool) (Config, Snapshot) {
	return hermesFixtureAt(t, short, "")
}
func RestartHermesFixture(t *testing.T, root string) (Config, Snapshot) {
	return hermesFixtureAt(t, false, root)
}
func hermesFixtureAt(t *testing.T, short bool, restartRoot string) (Config, Snapshot) {
	t.Helper()
	t.Setenv("AIDEV_HERMES_MANAGED_GATEWAY", "")
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, knowledgePath) {
			respond(w, object{"knowledge_content": []string{"matched"}})
			return
		}
		data := withKnowledge()
		data["runtime_mcp"] = true
		data["resources"] = []object{{"type": "knowledgebase", "id": 1}}
		data["model"] = object{"llm_code": "primary", "support_upload": object{"vision": true}}
		respond(w, data)
	})
	if restartRoot != "" {
		cl.http.Transport = fixtureDial{cl.http.Transport, strings.TrimSuffix(strings.TrimPrefix(cl.c.Endpoint, "https://"), "/prefix/")}
		cl.c.Endpoint = "https://192.0.2.1/prefix/"
		cl.c.Root = restartRoot
	}
	if short {
		// Darwin's Unix socket pathname limit is shorter than t.TempDir plus
		// the runtime home suffix. Use a private short test directory.
		root, err := os.MkdirTemp("", "h")
		must(t, err)
		t.Cleanup(func() { os.RemoveAll(root) })
		cl.c.Root, err = filepath.EvalSymlinks(root)
		must(t, err)
	}
	cl.c.Engine = "hermes"
	cl.c.HermesModel = true
	cl.c.Version = "v1"
	cl.c.Native = object{"model": object{"base_url": "https://model.example/v1", "api_key": "obsolete"}, "updates": object{"check": true}}
	cl.c.EngineEnv = map[string]string{"AIDEV_HERMES_APP_AUTH": "obsolete", "AIDEV_HERMES_MODEL_TOKEN": "obsolete", "AIDEV_HERMES_BUILTIN_MCP": "obsolete", "OPENAI_API_KEY": "obsolete", "HERMES_TUI_GATEWAY_URL": "obsolete"}
	s, e := cl.Sync(context.Background())
	must(t, e)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/chat/completions" || r.Header.Get("X-Model-Name") != "primary" || r.Header.Get("Authorization") != "Bearer test-token" || r.Header.Get("X-AIDev-Hermes-Session") != "" {
			t.Error("model routing mismatch")
		}
		var request object
		if json.NewDecoder(r.Body).Decode(&request) != nil {
			t.Error("invalid model body")
			return
		}
		if messages, _ := request["messages"].([]any); len(messages) > 0 {
			last := messages[len(messages)-1].(object)
			if last["role"] == "user" {
				tools, _ := request["tools"].([]any)
				if len(tools) != 1 || tools[0].(object)["function"].(object)["name"] != "knowledge_retrieval" {
					t.Error("missing Go tool")
					w.WriteHeader(400)
					return
				}
				key := regexp.MustCompile("reference_key=\"([a-f0-9]+)\"").FindStringSubmatch(last["content"].(string))
				if len(key) != 2 {
					t.Error("missing reference")
					return
				}
				args, _ := json.Marshal(object{"reference_key": key[1], "query": "test"})
				call := object{"id": "lookup", "type": "function", "function": object{"name": "knowledge_retrieval", "arguments": string(args)}}
				json.NewEncoder(w).Encode(object{"choices": []object{{"finish_reason": "tool_calls", "message": object{"role": "assistant", "tool_calls": []object{call}}}}})
				return
			}
			if last["role"] != "tool" || last["tool_call_id"] != "lookup" || !strings.Contains(last["content"].(string), "matched") {
				t.Error("missing tool result")
				return
			}
		}
		json.NewEncoder(w).Encode(object{"ok": true})
	}))
	t.Cleanup(server.Close)
	s.route.endpoint = server.URL
	s.route.transport = server.Client().Transport
	return cl.c, s
}

func TestHermesProfile(t *testing.T) {
	_, s := HermesFixture(t)
	cfg, e := readProfile(s.Path, "config.yaml")
	must(t, e)
	if section(cfg, "model")["default"] != "primary" || section(cfg, "model")["supports_vision"] != true || section(cfg, "updates")["check"] != true || section(cfg, "model_catalog")["enabled"] != false || section(cfg, "mcp_servers")[builtinName] != nil {
		t.Fatal("incorrect settings")
	}
	raw, e := os.ReadFile(filepath.Join(s.Path, "config.yaml"))
	must(t, e)
	for _, secret := range []string{"test-token", "test-secret", "model.example", "obsolete"} {
		if bytes.Contains(raw, []byte(secret)) {
			t.Fatal("sensitive snapshot")
		}
	}
	files, e := os.ReadDir(filepath.Join(s.Path, "plugins"))
	must(t, e)
	if len(files) != 0 {
		t.Fatal("unexpected plugin payload")
	}
}
func TestHermesHomePreservesState(t *testing.T) {
	c, s := HermesFixture(t)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	home := live.Environment["HERMES_HOME"]
	if home == s.Path || home != filepath.Join(c.Root, "hermes-runtime") {
		t.Fatal("shared snapshot")
	}
	for _, name := range []string{"state.db", "skills/private", "SOUL.md"} {
		must(t, os.WriteFile(filepath.Join(home, name), []byte("mutable"), 0600))
	}
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	if _, other, e := s.StartProxy(ctx); e == nil {
		other.Close()
		t.Fatal("two writers")
	} else if e != context.DeadlineExceeded {
		t.Fatal(e)
	}
	p.Close()
	_, next, e := s.StartProxy(context.Background())
	must(t, e)
	defer next.Close()
	for name, want := range map[string]string{"state.db": "mutable", "skills/private": "mutable", "SOUL.md": "A\n\nB"} {
		raw, e := os.ReadFile(filepath.Join(home, name))
		must(t, e)
		if string(raw) != want {
			t.Fatal("state lost or snapshot mutated", name)
		}
	}
}
func TestHermesHomeConflicts(t *testing.T) {
	for _, name := range []string{"config.yaml", "SOUL.md", "plugins", "skills", "plugins/aidev-runtime", "state.db", "state.db-wal", "models_dev_cache.json"} {
		t.Run(name, func(t *testing.T) {
			c, s := HermesFixture(t)
			dest := filepath.Join(c.Root, "hermes-runtime", name)
			must(t, os.MkdirAll(filepath.Dir(dest), 0700))
			foreign := filepath.Join(c.Root, "foreign")
			must(t, os.WriteFile(foreign, []byte("keep"), 0600))
			must(t, os.Symlink(foreign, dest))
			if _, p, e := s.StartProxy(context.Background()); e == nil {
				p.Close()
				t.Fatal("accepted conflict")
			}
			raw, e := os.ReadFile(dest)
			must(t, e)
			if string(raw) != "keep" {
				t.Fatal("changed unrelated file")
			}
		})
	}
}
func TestHermesModelSession(t *testing.T) {
	_, s := HermesFixture(t)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	cfg, e := readProfile(live.Environment["HERMES_HOME"], "config.yaml")
	must(t, e)
	base := section(section(cfg, "providers"), "bkaidev")["api"].(string)
	post := func(url string, hints []string, model string, want int) {
		t.Helper()
		b, _ := json.Marshal(object{"model": model})
		req, e := http.NewRequest("POST", url+"/chat/completions", bytes.NewReader(b))
		must(t, e)
		for _, h := range hints {
			req.Header.Add("X-AIDev-Hermes-Session", h)
		}
		resp, e := http.DefaultClient.Do(req)
		must(t, e)
		resp.Body.Close()
		if resp.StatusCode != want {
			t.Fatal("unexpected status", resp.StatusCode)
		}
	}
	post(base, []string{"s"}, "primary", 403)
	p.Bind("s")
	for _, hints := range [][]string{nil, {"other"}, {"s", "s"}} {
		post(base, hints, "primary", 403)
	}
	post(base, []string{"s"}, "foreign", 403)
	post("http://"+p.host+"/v1", []string{"s"}, "primary", 403)
	post(base, []string{"s"}, "primary", 200)
	must(t, p.EndPrompt())
	post(base, []string{"s"}, "primary", 403)
}
func TestHermesUnsupportedModes(t *testing.T) {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) { t.Error("unexpected sync") })
	cl.c.Engine = "hermes"
	for i := 0; i < 3; i++ {
		cl.c.Mounted = i == 0
		cl.c.HermesGateway = nil
		if i == 1 {
			cl.c.HermesGateway = []string{""}
		}
		if i == 2 {
			cl.c.HermesGateway = []string{}
		}
		if _, e := cl.Sync(context.Background()); e == nil {
			t.Fatal("downgraded managed mode")
		}
	}
}

func TestHermesAffinity(t *testing.T) {
	var a hermesAffinity
	env := map[string]string{}
	a.listen(t.TempDir(), env)
	if a.socket == nil {
		t.Fatal("no listener")
	}
	defer a.socket.Close()
	sock, e := net.Dial("unixgram", env["AIDEV_HERMES_OBSERVER_SOCKET"])
	must(t, e)
	defer sock.Close()
	key := "gwk_" + strings.Repeat("a", 24)
	a.bind("one")
	send := func(session string, value any, ns int64) {
		b, e := json.Marshal([]any{"affinity", session, value, ns})
		must(t, e)
		_, e = sock.Write(b)
		must(t, e)
	}
	send("other", key, time.Now().UnixNano())
	send("one", key, 1)
	send("one", key, time.Now().Add(time.Hour).UnixNano())
	if a.matches(key) {
		t.Fatal("foreign or stale affinity")
	}
	send("one", key, time.Now().UnixNano())
	if !a.matches(key) {
		t.Fatal("valid affinity rejected")
	}
	send("one", nil, time.Now().UnixNano())
	if a.matches(key) {
		t.Fatal("revoked affinity retained")
	}
	a.bind("")
	if a.matches("one") {
		t.Fatal("inactive session")
	}
}

func TestHermesToolSelection(t *testing.T) {
	c := Config{Engine: "hermes"}
	var servers []server
	must(t, json.Unmarshal([]byte(`[{"mcp_code":"docs","url":"https://192.0.2.1/mcp","transport":"sse","status":"ready","is_selected_all":false,"selected_tools":[{"tool_name":"read"}]},{"mcp_code":"disabled","url":"https://192.0.2.1/mcp","status":"ready","is_selected_all":false}]`), &servers))
	entries, e := c.servers(context.Background(), servers)
	must(t, e)
	docs := entries["docs"].(object)
	included := section(docs, "tools")["include"].([]string)
	if docs["url"] != placeholder || docs["transport"] != "sse" || len(included) != 1 || included[0] != "read" || entries["disabled"].(object)["enabled"] != false {
		t.Fatal("selection broadened")
	}
}
func TestHermesRejectsChangedSnapshot(t *testing.T) {
	_, s := HermesFixture(t)
	must(t, os.WriteFile(filepath.Join(s.Path, "config.yaml"), []byte("changed"), 0600))
	if _, p, e := s.StartProxy(context.Background()); e == nil {
		p.Close()
		t.Fatal("accepted changed plugin")
	}
}

func TestHermesLaunchDeadline(t *testing.T) {
	_, s := HermesFixture(t)
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Millisecond)
	defer cancel()
	if _, second, err := s.StartProxyFor(context.Background(), ctx); err == nil {
		second.Close()
		t.Fatal("acquired busy home")
	} else if err != context.DeadlineExceeded {
		t.Fatal(err)
	}
}

func TestHermesRecoveryAfterInterruptedRelease(t *testing.T) {
	c, s := HermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	must(t, os.Mkdir(home, 0700))
	stale := filepath.Join(c.Root, ".hermes-123456789", "profile", "config.yaml")
	must(t, os.Symlink(stale, filepath.Join(home, "config.yaml")))
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	if target, e := os.Readlink(filepath.Join(home, "config.yaml")); e != nil || target == stale {
		t.Fatal("stale link")
	}
	cache, e := readProfile(home, "models_dev_cache.json")
	must(t, e)
	if cache["bkaidev"] == nil {
		t.Fatal("no cache seed")
	}
}

func TestHermesPythonHomeMigration(t *testing.T) {
	c, s := HermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	for _, dir := range []string{"plugins/aidev-observe", "plugins/private", "skills/retired", "skills/local"} {
		must(t, os.MkdirAll(filepath.Join(home, dir), 0700))
	}
	for _, name := range []string{"config.yaml", "SOUL.md", "state.db", "skills/retired/SKILL.md", "skills/local/SKILL.md", "plugins/aidev-observe/plugin.yaml", "plugins/private/plugin.yaml"} {
		must(t, os.WriteFile(filepath.Join(home, name), []byte("keep"), 0600))
	}
	must(t, os.WriteFile(filepath.Join(home, legacyLedger), []byte(`["retired"]`), 0600))
	for i := 0; i < 2; i++ {
		_, p, e := s.StartProxy(context.Background())
		must(t, e)
		if _, e = os.Readlink(filepath.Join(home, "config.yaml")); e != nil {
			p.Close()
			t.Fatal(e)
		}
		p.Close()
	}
	backups, e := filepath.Glob(filepath.Join(home, ".aidev-python-*"))
	must(t, e)
	if len(backups) != 1 {
		t.Fatal("expected one migration")
	}
	for _, file := range []string{"config.yaml", "SOUL.md", "skills-retired/SKILL.md", "plugins-aidev-observe/plugin.yaml"} {
		if raw, e := os.ReadFile(filepath.Join(backups[0], file)); e != nil || string(raw) != "keep" {
			t.Fatal("lost backup", file)
		}
	}
	for _, file := range []string{"state.db", "skills/local/SKILL.md", "plugins/private/plugin.yaml"} {
		if raw, e := os.ReadFile(filepath.Join(home, file)); e != nil || string(raw) != "keep" {
			t.Fatal("lost user file", file)
		}
	}
	if _, e = os.Lstat(filepath.Join(home, "skills", "retired")); !os.IsNotExist(e) {
		t.Fatal("stale skill active")
	}
}
func TestHermesInvalidLedgerKeepsOriginals(t *testing.T) {
	c, s := HermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	must(t, os.MkdirAll(filepath.Join(home, "skills"), 0700))
	must(t, os.WriteFile(filepath.Join(home, "config.yaml"), []byte("keep"), 0600))
	must(t, os.Symlink(c.Root, filepath.Join(home, "skills", "link")))
	for _, raw := range []string{"null", `[".."]`, `["../state.db"]`, `["link"]`, `["a","a"]`} {
		must(t, os.WriteFile(filepath.Join(home, legacyLedger), []byte(raw), 0600))
		if _, p, e := s.StartProxy(context.Background()); e == nil {
			p.Close()
			t.Fatal("accepted unsafe ledger")
		}
		if data, e := os.ReadFile(filepath.Join(home, "config.yaml")); e != nil || string(data) != "keep" {
			t.Fatal("moved config before validation")
		}
	}
}

func TestHermesPreLedgerMigration(t *testing.T) {
	legacyFixtures(t)
	for _, mode := range []string{"verified", "foreign", "ambiguous", "linked", "custom-plugin", "unrelated"} {
		t.Run(mode, func(t *testing.T) {
			c, s := HermesFixture(t)
			home := filepath.Join(c.Root, "hermes-runtime")
			for _, dir := range []string{"skills/unknown", "plugins/aidev-observe", "plugins/private"} {
				must(t, os.MkdirAll(filepath.Join(home, dir), 0700))
			}
			cfg := "plugins:\n  enabled:\n  - aidev-observe\n"
			if mode == "unrelated" {
				cfg = "description: aidev-observe\n"
			}
			source := hermesObserver
			if mode == "foreign" {
				source = []byte("custom")
			}
			for name, content := range map[string][]byte{"config.yaml": []byte(cfg), "plugins/aidev-observe/__init__.py": source, "skills/unknown/SKILL.md": []byte("legacy"), "state.db": []byte("history"), "plugins/private/plugin.yaml": []byte("custom")} {
				must(t, os.WriteFile(filepath.Join(home, name), content, 0600))
			}
			switch mode {
			case "ambiguous":
				must(t, os.Mkdir(filepath.Join(home, ".aidev-pre-manifest-skills"), 0700))
			case "linked":
				must(t, os.Symlink(c.Root, filepath.Join(home, "SOUL.md")))
			case "custom-plugin":
				must(t, os.Mkdir(filepath.Join(home, "plugins/aidev-runtime"), 0700))
			}
			_, p, err := s.StartProxy(context.Background())
			if p != nil {
				p.Close()
			}
			if (err == nil) != (mode == "verified") {
				t.Fatal("migration decision", mode, err)
			}
			archives, e := filepath.Glob(filepath.Join(home, ".aidev-python-*"))
			must(t, e)
			legacy := filepath.Join(home, "skills/unknown/SKILL.md")
			if mode == "verified" {
				if len(archives) != 1 {
					t.Fatal("backup")
				}
				if _, err := os.Lstat(legacy); !os.IsNotExist(err) {
					t.Fatal("unverified skill still discoverable")
				}
				legacy = filepath.Join(archives[0], ".aidev-pre-manifest-skills/unknown/SKILL.md")
				_, again, err := s.StartProxy(context.Background())
				must(t, err)
				again.Close()
			} else if len(archives) != 0 {
				t.Fatal("partial migration")
			}
			for path, want := range map[string]string{legacy: "legacy", filepath.Join(home, "state.db"): "history", filepath.Join(home, "plugins/private/plugin.yaml"): "custom"} {
				raw, e := os.ReadFile(path)
				must(t, e)
				if string(raw) != want {
					t.Fatal("lost volume data")
				}
			}
		})
	}
}

func TestHermesAutoGatewayPolicy(t *testing.T) {
	for _, mode := range []string{"auto", "managed", "explicit"} {
		t.Run(mode, func(t *testing.T) {
			c, s := HermesFixture(t)
			if mode == "managed" {
				t.Setenv("AIDEV_HERMES_MANAGED_GATEWAY", "1")
			}
			if mode == "explicit" {
				cfg, e := readProfile(s.Path, "config.yaml")
				must(t, e)
				cfg["gateway"] = object{"unmanaged_idle_exit_seconds": 0}
				raw, e := json.Marshal(cfg)
				must(t, e)
				must(t, os.WriteFile(filepath.Join(s.Path, "config.yaml"), raw, 0600))
				s.files, e = managedDigest(s.Path, "hermes")
				must(t, e)
			}
			live, p, e := s.StartProxy(context.Background())
			must(t, e)
			defer p.Close()
			cfg, e := readProfile(live.Environment["HERMES_HOME"], "config.yaml")
			must(t, e)
			got := section(cfg, "gateway")["unmanaged_idle_exit_seconds"]
			if mode == "managed" && got != nil || mode == "auto" && got != json.Number("1") || mode == "explicit" && got != json.Number("0") {
				t.Fatal("idle policy", c.Engine, got)
			}
		})
	}
}
func TestHermesLiveGatewayPreservesHome(t *testing.T) {
	t.Setenv("TMPDIR", "/tmp")
	c, s := ManagedHermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	must(t, os.Mkdir(home, 0700))
	ln, e := net.Listen("unix", filepath.Join(home, "gateway.sock"))
	must(t, e)
	defer ln.Close()
	if _, p, e := s.StartProxy(context.Background()); e == nil {
		p.Close()
		t.Fatal("attached to unknown owner")
	}
	for _, name := range []string{"config.yaml", "models_dev_cache.json", "SOUL.md"} {
		if _, err := os.Lstat(filepath.Join(home, name)); !os.IsNotExist(err) {
			t.Fatal("modified busy home")
		}
	}
}

func legacyFixtures(t *testing.T) {
	a, b := legacyObserverDigest, legacyBuiltinDigest
	t.Cleanup(func() { legacyObserverDigest, legacyBuiltinDigest = a, b })
	legacyObserverDigest = fmt.Sprintf("%x", sha256.Sum256(hermesObserver))
	legacyBuiltinDigest = fmt.Sprintf("%x", sha256.Sum256(hermesBuiltin))
}

var hermesObserver = []byte("legacy observer fixture")
var hermesBuiltin = []byte("legacy runtime fixture")

func TestHermesPreLedgerShippedRevisions(t *testing.T) {
	legacyFixtures(t)
	observer, builtin := string(hermesObserver), string(hermesBuiltin)
	for _, mode := range []string{"shipped", "modified-observer", "modified-runtime", "swapped"} {
		t.Run(mode, func(t *testing.T) {
			root := t.TempDir()
			must(t, os.WriteFile(filepath.Join(root, "config.yaml"), []byte("plugins:\n  enabled:\n  - aidev-observe\n"), 0600))
			a, b := observer, builtin
			switch mode {
			case "modified-observer":
				a += "#"
			case "modified-runtime":
				b += "#"
			case "swapped":
				a, b = b, a
			}
			for name, src := range map[string]string{"aidev-observe": a, "aidev-runtime": b} {
				dir := filepath.Join(root, "plugins", name)
				must(t, os.MkdirAll(dir, 0700))
				must(t, os.WriteFile(filepath.Join(dir, "__init__.py"), []byte(src), 0600))
			}
			home, e := os.Open(root)
			must(t, e)
			defer home.Close()
			ok, e := preLedgerHome(home)
			if mode == "shipped" && (!ok || e != nil) || mode != "shipped" && (ok || e == nil) {
				t.Fatal("unexpected ownership decision", ok, e)
			}
		})
	}
}

func TestHermesAffinityShortPathAndClock(t *testing.T) {
	var a hermesAffinity
	env := map[string]string{}
	a.listen(filepath.Join(t.TempDir(), strings.Repeat("d", 110)), env)
	if a.shortDir == "" || a.socket == nil {
		t.Fatal("long socket")
	}
	defer os.RemoveAll(a.shortDir)
	defer a.socket.Close()
	a.bind("session")
	key := "gwk_" + strings.Repeat("b", 24)
	for _, delta := range []int64{-257, -256} {
		b, e := json.Marshal([]any{"affinity", "session", key, a.started + delta})
		must(t, e)
		a.observe(b)
		if (a.key == key) != (delta == -256) {
			t.Fatal("clock boundary", delta)
		}
	}
}

func TestHermesPreLedgerInterrupted(t *testing.T) {
	legacyFixtures(t)
	for _, tampered := range []bool{false, true} {
		c, s := HermesFixture(t)
		home := filepath.Join(c.Root, "hermes-runtime")
		must(t, os.MkdirAll(filepath.Join(home, "plugins"), 0700))
		cfg := filepath.Join(home, "config.yaml")
		must(t, os.WriteFile(cfg, []byte("plugins:\n  enabled:\n  - aidev-observe\n"), 0600))
		f, e := os.Open(home)
		must(t, e)
		name, e := migrationName(f)
		f.Close()
		must(t, e)
		archive := filepath.Join(home, name)
		observer := filepath.Join(archive, "plugins-aidev-observe")
		must(t, os.MkdirAll(observer, 0700))
		source := hermesObserver
		if tampered {
			source = []byte("foreign")
		}
		must(t, os.WriteFile(filepath.Join(observer, "__init__.py"), source, 0600))
		_, p, e := s.StartProxy(context.Background())
		if p != nil {
			p.Close()
		}
		if (e != nil) != tampered {
			t.Fatal("resume decision", tampered, e)
		}
		if !tampered {
			cfg = filepath.Join(archive, "config.yaml")
		}
		if _, e = os.Stat(cfg); e != nil {
			t.Fatal("lost original config")
		}
	}
}

func TestHermesLeaseGuards(t *testing.T) {
	_, s := ManagedHermesFixture(t)
	ctx := context.Background()
	live, p, e := s.StartProxy(ctx)
	must(t, e)
	defer p.Close()
	export := func() *isolation.Handoff { return p.HermesTransfer(live, [32]byte{}) }
	if export() != nil || !p.Park() {
		t.Fatal("active handoff")
	}
	h := export()
	if h == nil {
		t.Fatal("not eligible")
	}
	route := p.route.mcp
	p.route.mcp = map[string]destination{"external": {}}
	if export() != nil {
		t.Fatal("external MCP transferred")
	}
	p.route.mcp = route
	for _, mutate := range []func(*isolation.HermesLease){
		func(l *isolation.HermesLease) { l.Generation++ },
		func(l *isolation.HermesLease) { l.Revision += "other" },
		func(l *isolation.HermesLease) { l.Scope = "foreign" },
		func(l *isolation.HermesLease) { l.Home += "/.." },
		func(l *isolation.HermesLease) { l.Inode++ },
		func(l *isolation.HermesLease) { l.Key = "invalid" },
		func(l *isolation.HermesLease) { l.Builtin = "/../bad" },
		func(l *isolation.HermesLease) { l.Files[0]++ },
	} {
		lease := *h.Hermes
		altered := *h
		altered.Hermes = &lease
		mutate(&lease)
		if _, proxy, e := s.ResumeHermes(ctx, ctx, &altered); e == nil || proxy != nil || altered.Model == nil {
			t.Fatal("unverified handoff consumed")
		}
	}
	if !p.Resume(s) {
		t.Fatal("failed export broke original proxy")
	}
}

// Simulate exec's close-on-exec behavior while keeping the transferred
// listener and observer open. The next generation must reopen the home lease.
func TestHermesLeaseRestore(t *testing.T) {
	for _, which := range []string{"valid", "foreign-link", "wrong-model-key"} {
		t.Run(which, func(t *testing.T) {
			ctx := context.Background()
			_, s := ManagedHermesFixture(t)
			live, p, e := s.StartProxy(ctx)
			must(t, e)
			defer p.Close()
			if !p.Park() {
				t.Fatal("busy")
			}
			h := p.HermesTransfer(live, [32]byte{})
			if h == nil {
				t.Fatal("no lease")
			}
			f, e := h.Model.(*net.TCPListener).File()
			must(t, e)
			h.Model, e = net.FileListener(f)
			f.Close()
			must(t, e)
			defer h.Model.Close()
			must(t, p.hermes.lock.Close())
			dest := filepath.Join(h.Hermes.Home, "config.yaml")
			if which == "foreign-link" {
				must(t, os.Remove(dest))
				must(t, os.Symlink("foreign", dest))
			}
			if which == "wrong-model-key" {
				h.Hermes.Key = strings.Repeat("f", 64)
			}
			next, q, e := s.ResumeHermes(ctx, ctx, h)
			if which != "valid" {
				if q != nil || e == nil {
					t.Fatal("foreign identity accepted")
				}
				if which == "foreign-link" {
					target, e := os.Readlink(dest)
					if e != nil || target != "foreign" {
						t.Fatal("overwrote foreign link")
					}
				}
				return
			}
			must(t, e)
			defer q.Close()
			if h.Observer != nil || q.hermes.affinity.socket == nil || next.Environment["AIDEV_HERMES_BUILTIN_MCP"] != "" || live.Environment["AIDEV_HERMES_BUILTIN_MCP"] != "" || !q.Resume(s) {
				t.Fatal("observer, routes or lock lost")
			}
		})
	}
}
