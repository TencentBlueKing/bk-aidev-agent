package platform

import (
	"context"
	"database/sql"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestHermesGatewayScopeWithoutObserver(t *testing.T) {
	home := t.TempDir()
	h, e := lockHermes(context.Background(), home)
	must(t, e)
	defer h.release()
	const first = "gwk_e23a1c08d5768fd38e97d0e1"
	const reset = "gwk_477555d711a94f49c71747b6"
	path := filepath.Join(home, "state.db")
	if h.matchesSession("sid", first) {
		t.Fatal("no evidence")
	}
	if _, e = os.Stat(path); !os.IsNotExist(e) {
		t.Fatal("created db")
	}
	db, e := sql.Open("sqlite3", path)
	must(t, e)
	defer db.Close()
	_, e = db.Exec(`PRAGMA journal_mode=WAL;
 CREATE TABLE sessions(id TEXT PRIMARY KEY,source TEXT,session_key TEXT,parent_session_id TEXT,model_config TEXT);
 CREATE TABLE conversation_generations(source TEXT,session_key TEXT,generation INTEGER);
 INSERT INTO sessions VALUES('sid','acp','agent:main:local:dm:sid',NULL,NULL),('other','acp','agent:main:local:dm:other',NULL,NULL)`)
	must(t, e)
	if !h.matchesSession("sid", first) || h.matchesSession("other", first) || h.matchesSession("sid", reset) {
		t.Fatal("wrong owner")
	}
	_, e = db.Exec("INSERT INTO conversation_generations VALUES('acp','agent:main:local:dm:sid',2)")
	must(t, e)
	if h.matchesSession("sid", first) || !h.matchesSession("sid", reset) {
		t.Fatal("stale generation")
	}
	_, e = db.Exec(`UPDATE sessions SET model_config='{"_branched_from":"parent"}',parent_session_id='parent'`)
	must(t, e)
	if h.matchesSession("sid", reset) {
		t.Fatal("accepted fork")
	}
}

func TestHermesStreamingTools(t *testing.T) {
	prefix := "data: " + `{"choices":[{"delta":{"role":"assistant"}}]}` + "\n\n"
	tail := "data: " + `{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"id","function":{"name":"lookup","arguments":"{"}}]}}]}` + "\n\n" +
		"data: " + `{"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"}"}}]},"finish_reason":"tool_calls"}]}` + "\n\n"

	msg, remaining, e := hermesResponse(strings.NewReader(prefix+tail+"data: [DONE]\n\n"), true)
	must(t, e)
	call := msg["tool_calls"].([]any)[0].(object)
	if call["function"].(object)["arguments"] != "{}" {
		t.Fatal("tool delta leaked or lost")
	}
	if string(remaining) != prefix+tail+"data: [DONE]\n\n" {
		t.Fatal("engine tool stream changed")
	}
	if _, _, e = hermesResponse(strings.NewReader(strings.Replace(tail, "tool_calls\"}]", "stop\"}]", 1)), true); e == nil {
		t.Fatal("executed incomplete stream")
	}
}
func TestHermesToolOwnership(t *testing.T) {
	_, s := HermesFixture(t)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	if live.Environment["AIDEV_HERMES_BUILTIN_MCP"] != "" {
		t.Fatal("obsolete endpoint")
	}
	p.Bind("one")
	body := object{"messages": []any{}, "tools": []any{object{"function": object{"name": "knowledge_retrieval"}}}}
	tools, e := p.hermesTools(context.Background(), body, "one")
	must(t, e)
	if tools != nil {
		t.Fatal("shadowed engine tool")
	}
	delete(body, "tools")
	tools, e = p.hermesTools(context.Background(), body, "one")
	must(t, e)
	p.Bind("two")
	msg := object{"tool_calls": []any{object{"id": "a", "type": "function", "function": object{"name": "knowledge_retrieval", "arguments": "{}"}}}}
	if again, e := tools.execute(context.Background(), p, body, msg); again || e == nil {
		t.Fatal("stale tool request")
	}
}

func TestHermesPlatformTool(t *testing.T) {
	var count int32
	snap := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/prefix" + discoveryPath:
			respond(w, object{"tools": []object{testTool("read", "v1")}})
		case "/prefix" + invokePath:
			var req object
			if json.NewDecoder(r.Body).Decode(&req) != nil || req["code"] != "read" || req["revision"] != "v1" {
				t.Error("lost authorization binding")
			}
			atomic.AddInt32(&count, 1)
			respond(w, object{"result": "answer"})
		default:
			t.Error("unexpected request")
		}
	})
	p := &ModelProxy{route: snap.route, builtin: &builtinServer{route: snap.route}, hermes: &hermesHome{}}
	p.Bind("sid")
	ctx := context.Background()
	body := object{"messages": []any{}}
	p.route.config.Native = object{"platform_toolsets": object{"acp": []any{"hermes-acp"}}}
	if h, e := p.hermesTools(ctx, body, "sid"); h != nil || e != nil {
		t.Fatal("ignored allowlist")
	}
	p.route.config.Native = object{"platform_toolsets": object{"acp": []any{"hermes-acp", "aidev_tools"}}}
	h, e := p.hermesTools(ctx, body, "sid")
	must(t, e)
	call := object{"id": "one", "type": "function", "function": object{"name": "read", "arguments": "{\"id\":1}"}}
	msg := object{"role": "assistant", "tool_calls": []any{call}}
	if ok, e := h.execute(ctx, p, body, msg); !ok || e != nil {
		t.Fatal("no dispatch", e)
	}
	if body["messages"].([]any)[1].(object)["content"] != "answer" {
		t.Fatal("wrong result")
	}
	if ok, e := h.execute(ctx, p, body, msg); ok || e == nil || atomic.LoadInt32(&count) != 1 {
		t.Fatal("repeated invocation")
	}
	var events []object
	h.update = func(u object) error { events = append(events, u); return nil }
	invalidCall := object{"id": "two", "type": "function", "function": object{"name": "read", "arguments": "{}"}}
	if ok, e := h.execute(ctx, p, body, object{"tool_calls": []any{invalidCall}}); !ok || e != nil {
		t.Fatal("missing tool error result", e)
	}
	if len(events) != 2 || events[0]["status"] != "in_progress" || events[1]["status"] != "failed" || events[0]["toolCallId"] != events[1]["toolCallId"] || atomic.LoadInt32(&count) != 1 {
		t.Fatal("failed execution event or side effect")
	}

}

type statusRecorder struct {
	*httptest.ResponseRecorder
	commits int
}

func (w *statusRecorder) WriteHeader(code int) { w.commits++; w.ResponseRecorder.WriteHeader(code) }

func TestHermesForwardStream(t *testing.T) {
	for _, mode := range []string{"success", "eof", "failure", "ordinary", "truncated", "foreign"} {
		t.Run(mode, func(t *testing.T) {
			var calls, invoked int32
			snap := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/prefix" + discoveryPath:
					respond(w, object{"tools": []object{testTool("read", "v1")}})
				case "/prefix" + invokePath:
					atomic.AddInt32(&invoked, 1)
					respond(w, object{"result": "answer"})
				default:
					t.Error("unexpected platform path")
				}
			})
			first := "data: " + `{"id":"first","choices":[{"delta":{"role":"assistant","content":"prefix","reasoning_content":"thinking"}}]}` + "\n\n" +
				"data: " + `{"id":"first","choices":[{"delta":{"tool_calls":[{"index":0,"id":"call1","function":{"name":"read","arguments":"{"}}]}}]}` + "\n\n" +
				"data: " + `{"id":"first","choices":[{"delta":{"tool_calls":[{"index":0,"id":"","function":{"arguments":"\"id\":1}"}}]},"finish_reason":"tool_calls"}]}` + "\n\n"
			done := "data: [DONE]\n\n"
			final := "data: " + `{"id":"final","choices":[{"delta":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}` + "\n\n" + done
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				var body object
				if json.NewDecoder(r.Body).Decode(&body) != nil {
					t.Error("model input")
					return
				}
				n := atomic.AddInt32(&calls, 1)
				if n == 2 {
					msgs := body["messages"].([]any)
					if len(msgs) != 3 || msgs[2].(object)["tool_call_id"] != "call1" || msgs[2].(object)["content"] != "answer" || msgs[1].(object)["reasoning_content"] != "thinking" {
						t.Error("lost continuation")
					}
					if mode == "failure" {
						w.Header().Set("Content-Type", "application/json")
						w.WriteHeader(429)
						io.WriteString(w, "{}")
						return
					}
				}
				w.Header().Set("Content-Type", "text/event-stream")
				switch {
				case n == 2 || mode == "ordinary":
					io.WriteString(w, final)
				case mode == "foreign":
					io.WriteString(w, strings.Replace(first, "read", "native", 1)+done)
				case mode == "truncated":
					io.WriteString(w, strings.Replace(first, "tool_calls\"}]", "stop\"}]", 1)+done)
				case mode == "eof":
					io.WriteString(w, first)
				default:
					io.WriteString(w, first+done)
				}
			}))
			defer upstream.Close()
			snap.route.endpoint = upstream.URL
			p := &ModelProxy{route: snap.route, builtin: &builtinServer{route: snap.route}, hermes: &hermesHome{}, client: upstream.Client()}
			p.Bind("sid")
			body := object{"stream": true, "messages": []any{object{"role": "user", "content": "test"}}}
			h, e := p.hermesTools(context.Background(), body, "sid")
			must(t, e)
			w := &statusRecorder{ResponseRecorder: httptest.NewRecorder()}
			p.forward(w, context.Background(), body, "primary", nil, false, h)
			code, want, n := 200, final, int32(1)
			switch mode {
			case "failure":
				code, want = 429, "{}"
				if w.Header().Get("Content-Type") != "application/json" {
					t.Fatal("stale headers")
				}
			case "ordinary":
				n = 0
			case "truncated":
				code, want, n = 502, "", 0
			case "foreign":
				want, n = strings.Replace(first, "read", "native", 1)+done, 0
			}
			if w.Code != code || w.commits != 1 || w.Body.String() != want || atomic.LoadInt32(&invoked) != n || atomic.LoadInt32(&calls) != 1+n {
				t.Fatal("response boundary", w.Code, w.commits, invoked, calls)
			}
		})
	}
}

func TestHermesCatalog(t *testing.T) {
	var loads int32
	snap := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/prefix"+discoveryPath {
			t.Error("unexpected invocation")
		}
		atomic.AddInt32(&loads, 1)
		respond(w, object{"tools": []object{testTool("read", "v1")}})
	})
	p := &ModelProxy{route: snap.route, builtin: &builtinServer{route: snap.route}, hermes: &hermesHome{}}
	p.Bind("sid")
	load := func(ctx context.Context) (*hermesTools, error) {
		return p.hermesTools(ctx, object{"messages": []any{}}, "sid")
	}
	results := make(chan *hermesTools, 8)
	for i := 0; i < cap(results); i++ {
		go func() {
			h, e := load(context.Background())
			if e != nil {
				t.Error(e)
			}
			results <- h
		}()
	}
	var first *hermesTools
	for i := 0; i < cap(results); i++ {
		h := <-results
		if h == nil {
			t.Fatal("missing tools")
		}
		if first == nil {
			first = h
		}
		if h.session != first.session || h.seen["prior"] {
			t.Fatal("catalog or call state was shared at the wrong scope")
		}
		h.seen["prior"] = true
	}
	if atomic.LoadInt32(&loads) != 1 {
		t.Fatal("repeated discovery")
	}
	p.hermesCatalog.expires = time.Time{}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := load(ctx); err != context.Canceled || atomic.LoadInt32(&loads) != 1 {
		t.Fatal("canceled refresh")
	}
	next, e := load(context.Background())
	must(t, e)
	if next.session == first.session || atomic.LoadInt32(&loads) != 2 {
		t.Fatal("stale catalog")
	}
}
