package platform

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/md5"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"aidev/adapter/internal/protocol"
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func fixture(t *testing.T, handler http.HandlerFunc) *Client {
	t.Helper()
	server := httptest.NewTLSServer(handler)
	t.Cleanup(server.Close)
	dir, err := filepath.EvalSymlinks(t.TempDir())
	must(t, err)
	c := Config{Root: filepath.Join(dir, "state"), Engine: "pi", Agent: "biz", App: "app", Version: "draft", Tenant: "tenant", Endpoint: server.URL + "/prefix/", Generation: 7, Poll: 0.01}
	cl := New(c, "test-token", "test-secret")
	cl.http.Transport = server.Client().Transport
	t.Cleanup(cl.Close)
	return cl
}
func basic() object {
	return object{"code": "biz", "app_code": "app", "allowed_access": true, "config_generation": 7, "prompt": object{"content": "fallback", "collection_content": []object{{"role": "system", "content": "A"}, {"role": "developer", "content": "B"}}}}
}
func respond(w http.ResponseWriter, v any) {
	json.NewEncoder(w).Encode(object{"result": true, "data": v})
}
func TestSyncAndReuse(t *testing.T) {
	for _, engine := range []string{"pi", "openclaw", "opencode", "hermes"} {
		t.Run(engine, func(t *testing.T) {
			cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/prefix/openapi/aidev/agents/v1/agents/app/" || r.URL.Query().Get("version") != "draft" || r.Method != "GET" {
					t.Error("wrong request")
				}
				var auth map[string]string
				if json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &auth) != nil || auth["bk_app_code"] != "app" || auth["access_token"] != "test-token" || auth["bk_app_secret"] != "test-secret" || r.Header.Get("X-Bk-Tenant-Id") != "tenant" {
					t.Error("authentication mismatch")
				}
				respond(w, basic())
			})
			cl.c.Engine = engine
			a, err := cl.Sync(context.Background())
			must(t, err)
			must(t, os.WriteFile(filepath.Join(a.Path, "workspace", "user.txt"), []byte("preserve"), 0600))
			b, err := cl.Sync(context.Background())
			must(t, err)
			if a.Revision != b.Revision || len(a.Environment) == 0 {
				t.Fatal("unstable snapshot")
			}
			link, err := os.Readlink(filepath.Join(cl.c.Root, "current"))
			must(t, err)
			if link != a.Revision {
				t.Fatal("bad current")
			}
			name := "AGENTS.md"
			if engine == "hermes" {
				name = "SOUL.md"
			}
			if engine == "openclaw" {
				name = "workspace/SOUL.md"
			}
			file := filepath.Join(a.Path, name)
			text, err := os.ReadFile(file)
			must(t, err)
			if string(text) != "A\n\nB" {
				t.Fatal("incorrect prompt")
			}
			must(t, filepath.Walk(a.Path, func(p string, s os.FileInfo, err error) error {
				if err != nil {
					return err
				}
				if s.IsDir() {
					return nil
				}
				raw, err := os.ReadFile(p)
				if bytes.Contains(raw, []byte("test-token")) || bytes.Contains(raw, []byte("test-secret")) || s.Mode().Perm() != 0600 {
					t.Error("unsafe file")
				}
				return err
			}))
			must(t, os.WriteFile(file, []byte("tampered"), 0600))
			if _, err = cl.Sync(context.Background()); err == nil {
				t.Fatal("reused changed snapshot")
			}
		})
	}
}
func TestFailedSyncRetainsPrevious(t *testing.T) {
	var mode int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		switch atomic.LoadInt32(&mode) {
		case 1:
			data["allowed_access"] = false
		case 2:
			data["code"] = "other"
		case 3:
			data["app_code"] = "other"
		case 4:
			data["config_generation"] = "7"
		case 5:
			data["prompt"] = object{"collection_content": []object{{"role": "user", "content": "wrong"}}}
		case 6:
			data["mcps"] = []object{{"mcp_code": "x"}, {"mcp_code": "x"}}
		case 7:
			// Pi now supports runtime MCP. Invalid knowledge bindings must still fail before publication.
			data["runtime_mcp"] = true
			data["knowledgebases"] = object{"items": []object{{"id": -1}}}
		case 8:
			http.Redirect(w, r, "/redirect", 302)
			return
		case 9:
			w.Write([]byte(`{"result":false,"data":{}}`))
			return
		case 10:
			data["config_generation"] = 8
		}
		respond(w, data)
	})
	a, err := cl.Sync(context.Background())
	must(t, err)
	for i := int32(1); i <= 10; i++ {
		atomic.StoreInt32(&mode, i)
		if _, err = cl.Sync(context.Background()); err == nil {
			t.Fatalf("accepted case %d", i)
		}
		link, err := os.Readlink(filepath.Join(cl.c.Root, "current"))
		must(t, err)
		if link != a.Revision {
			t.Fatalf("changed revision %d", i)
		}
	}
	cl.c.Version = "v1"
	cl.c.Revision = protocol.PublishedRevision("v1", 7)
	if _, err = cl.Sync(context.Background()); err == nil {
		t.Fatal("accepted mismatched publication")
	}
}
func TestLockAndOwner(t *testing.T) {
	var calls int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) { atomic.AddInt32(&calls, 1); respond(w, basic()) })
	lock, err := lockRoot(cl.c.Root, cl.c.Identity())
	must(t, err)
	if _, err = cl.Sync(context.Background()); err == nil {
		t.Fatal("duplicate publisher")
	}
	must(t, lock.Close())
	cl.c.Subject = "new"
	if _, err = cl.Sync(context.Background()); err == nil {
		t.Fatal("wrong owner")
	}
	if atomic.LoadInt32(&calls) != 0 {
		t.Fatal("unexpected network request")
	}
}

type cancelWriter struct {
	cancel context.CancelFunc
	bytes.Buffer
}

func (w *cancelWriter) Write(p []byte) (int, error) { w.cancel(); return w.Buffer.Write(p) }
func TestWatchRetryAndCancel(t *testing.T) {
	var calls int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if atomic.AddInt32(&calls, 1) == 1 {
			http.Error(w, "test-secret", 500)
			return
		}
		respond(w, basic())
	})
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	out := &cancelWriter{cancel: cancel}
	var stderr bytes.Buffer
	if err := cl.Run(ctx, true, out, &stderr); err != context.Canceled {
		t.Fatal(err)
	}
	if !json.Valid(out.Bytes()) || strings.Contains(stderr.String(), "test-secret") || !strings.Contains(stderr.String(), "retained") {
		t.Fatal("watch recovery failed")
	}
}
func TestMCPSelection(t *testing.T) {
	c := Config{Engine: "pi"}
	var servers []server
	must(t, json.Unmarshal([]byte(`[{"mcp_code":"pending"},{"mcp_code":"docs","status":"ready","url":"https://192.0.2.1/mcp","is_selected_all":false}]`), &servers))
	v, err := c.servers(context.Background(), servers)
	must(t, err)
	if len(v) != 1 || v["docs"].(object)["enabled"] != false {
		t.Fatal("empty selection broadened")
	}
	c.Names = []string{"pending"}
	if _, err = c.servers(context.Background(), servers); err == nil {
		t.Fatal("missing binding")
	}
	c.Names = nil
	for _, bad := range []string{"http://localhost", "http://127.0.0.1", "http://[::1]", "https://user@example.org", "file:///x"} {
		servers[1].URL = bad
		if _, err = c.servers(context.Background(), servers); err == nil {
			t.Fatal("unsafe target")
		}
	}
}
func archive(t *testing.T, files ...string) []byte {
	var buf bytes.Buffer
	z := zip.NewWriter(&buf)
	for _, name := range files {
		w, err := z.Create(name)
		must(t, err)
		_, err = io.WriteString(w, "content")
		must(t, err)
	}
	must(t, z.Close())
	return buf.Bytes()
}
func TestSkillDownload(t *testing.T) {
	data := archive(t, "pkg/SKILL.md", "pkg/sub/readme")
	var corrupt int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/skill/42/") {
			q := r.URL.Query()
			if q.Get("version") != "pin" || q.Get("agent_version") != "draft" || q.Get("download_mode") != "url" {
				t.Error("missing pin")
			}
			digest := fmt.Sprintf("%x", md5.Sum(data))
			if atomic.LoadInt32(&corrupt) != 0 {
				digest = "invalid"
			}
			respond(w, object{"id": 42, "version": "pin", "skill_code": "demo", "archive_base64": base64.StdEncoding.EncodeToString(data), "file_md5": digest})
			return
		}
		d := basic()
		d["skills"] = []object{{"id": 42, "skill_code": "demo"}}
		respond(w, d)
	})
	cl.c.Pins = map[int64]string{42: "pin"}
	a, err := cl.Sync(context.Background())
	must(t, err)
	body, err := os.ReadFile(filepath.Join(a.Path, "skills/demo/SKILL.md"))
	must(t, err)
	if string(body) != "content" {
		t.Fatal("missing skill")
	}
	atomic.StoreInt32(&corrupt, 1)
	if _, err = cl.Sync(context.Background()); err == nil {
		t.Fatal("ignored checksum")
	}
}
func TestArchiveBoundaries(t *testing.T) {
	for _, name := range []string{"../bad", "a/../../bad", "/absolute", "a\\b", "skill.md", "SKILL.md"} {
		if err := unpack(archive(t, "SKILL.md", name), t.TempDir(), 100); err == nil {
			t.Fatal(name)
		}
	}
	if err := unpack(archive(t, "SKILL.md"), t.TempDir(), 2); err == nil {
		t.Fatal("size limit")
	}
}

func TestArchiveRequestHasNoPlatformHeaders(t *testing.T) {
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		for _, k := range []string{"Authorization", "X-Bkapi-Authorization", "X-Bk-Tenant-Id", "Cookie"} {
			if r.Header.Get(k) != "" {
				t.Error("unexpected header", k)
			}
		}
		io.WriteString(w, "artifact")
	}))
	defer srv.Close()
	data, err := fetchArchive(context.Background(), srv.Client(), srv.URL)
	must(t, err)
	if string(data) != "artifact" {
		t.Fatal("unexpected data")
	}
	cl := New(Config{Endpoint: "https://example.org", Downloads: []string{"https://example.org"}}, "private", "private")
	defer cl.Close()
	for _, raw := range []string{srv.URL, "https://192.0.2.2/file", "http://example.org"} {
		if _, err = cl.download(context.Background(), raw); err != invalid {
			t.Fatal("unsafe download accepted")
		}
	}
}
func TestModelAndToolRestrictions(t *testing.T) {
	c := Config{Engine: "pi", PlatformModel: true}
	model, vision, err := c.model(info{Model: object{"llm_code": "model", "support_upload": object{"vision": true}}})
	must(t, err)
	if model != "model" || !vision {
		t.Fatal("model capabilities lost")
	}
	if _, _, err = c.model(info{Model: object{"llm_code": "bad model"}}); err == nil {
		t.Fatal("invalid model")
	}
	var servers []server
	must(t, json.Unmarshal([]byte(`[{"mcp_code":"docs","status":"ready","url":"https://192.0.2.1/mcp","is_selected_all":false,"selected_tools":[{"tool_name":"read"}]}]`), &servers))
	selected, err := c.servers(context.Background(), servers)
	must(t, err)
	if selected["docs"].(object)["selectedTools"].([]string)[0] != "read" {
		t.Fatal("selection lost")
	}
	servers[0].Tools[0].Name = "*"
	if _, err = c.servers(context.Background(), servers); err == nil {
		t.Fatal("wildcard tool")
	}
}
