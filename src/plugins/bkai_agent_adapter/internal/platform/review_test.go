package platform

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
)

func TestNestedConflictClassification(t *testing.T) {
	for _, code := range []string{"ABORTED", "FAILED_PRECONDITION"} {
		var calls int32
		cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
			if atomic.AddInt32(&calls, 1) == 1 {
				w.WriteHeader(409)
				fmt.Fprintf(w, `{"code":409,"error":{"code":"%s"}}`, code)
				return
			}
			respond(w, basic())
		})
		_, err := cl.fetch(context.Background(), false)
		if (code == "ABORTED") != (err == nil) || atomic.LoadInt32(&calls) != map[string]int32{"ABORTED": 2, "FAILED_PRECONDITION": 1}[code] {
			t.Fatal(code)
		}
	}
}
func TestWatchRejectsInvalidInterval(t *testing.T) {
	cl := fixture(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") })
	cl.c.Poll = 0
	if cl.Run(context.Background(), true, io.Discard, io.Discard) != invalid {
		t.Fatal("invalid poll")
	}
}
func TestKnowledgeZeroAndLabels(t *testing.T) {
	b, e := runtimeBinding(info{Generation: json.RawMessage("1"), Knowledge: object{"items": []any{object{"id": json.Number("1"), "name": "<a&b>"}}, "knowledge_template_id": json.Number("0")}})
	if e != nil || b.options["knowledge_template_id"] != nil || !strings.Contains(b.summary, "<a&b>") {
		t.Fatal("template or label")
	}
}
func TestPiAllSelectedStillRequiresKnownServer(t *testing.T) {
	p := registryProxy(t)
	p.route.mcp["docs"] = destination{}
	result, ok := p.resolvePiTools(object{"builtinTools": []any{}, "externalTools": []any{object{"exposedName": "docs__read", "server": "docs", "tool": "read"}, object{"exposedName": "unknown__read", "server": "unknown", "tool": "read"}}})
	if !ok || len(result) != 1 || result["docs__read"].Server != "docs" {
		t.Fatal("attribution")
	}
}
func TestExplicitCredentialOrigins(t *testing.T) {
	c := Config{AuthOrigins: []string{"http://gateway:80"}}
	for _, raw := range []string{"http://gateway/mcp", "http://gateway:81", "https://gateway", "http://gateway.other", "http://user@gateway"} {
		u, _ := url.Parse(raw)
		if c.authorizedOrigin(u) != (raw == "http://gateway/mcp") {
			t.Fatal(raw)
		}
	}
	if _, err := messageURL("https://example.org:443/service/sse", "https://example.org/service/messages"); err != nil {
		t.Fatal(err)
	}
}

func TestNativeChildDoesNotBorrowTrace(t *testing.T) {
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Traceparent") != "" {
			t.Error("parent trace inherited")
		}
		data, _ := io.ReadAll(r.Body)
		if strings.Contains(string(data), "private-dir") {
			t.Error("parent workspace inherited")
		}
	})
	p, url, key := startLocal(t, s)
	p.BindTurn("parent", "00-11111111111111111111111111111111-2222222222222222-01", "private-dir")
	if post(t, url, key, "child", sample).StatusCode != 200 {
		t.Fatal("child rejected")
	}
}
func TestTurnModelScopedAndFingerprint(t *testing.T) {
	models := make(chan string, 2)
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) { models <- r.Header.Get("X-Model-Name") })
	p, url, key := startLocal(t, s)
	p.BindModel("one", "", "", "selection")
	if post(t, url, key, "one", sample).StatusCode != 200 || <-models != "selection" {
		t.Fatal("missing override")
	}
	must(t, p.EndPrompt())
	p.Bind("two")
	if post(t, url, key, "two", sample).StatusCode != 200 || <-models != "primary" {
		t.Fatal("override leaked")
	}
	a, e := s.RequestFingerprint([]string{"cmd"}, "text")
	must(t, e)
	b, e := s.ModelFingerprint([]string{"cmd"}, "text", "selection")
	must(t, e)
	if a == b {
		t.Fatal("override missing from fingerprint")
	}
}
func TestDraftRefreshUsesPlatformAuth(t *testing.T) {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		var auth object
		if json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &auth) != nil || auth["bk_app_secret"] != "test-secret" || auth["access_token"] != "rotated" {
			t.Error("missing platform credentials")
		}
		d := basic()
		d["model"] = object{"llm_code": "primary", "fallback_model": "updated"}
		respond(w, d)
	})
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/models" || strings.Contains(r.Header.Get("X-Bkapi-Authorization"), "test-secret") {
			t.Error("catalog isolation")
		}
		io.WriteString(w, `{"data":[{"id":"updated"}]}`)
	})
	s.route.config = cl.c
	s.route.platformTransport = cl.http.Transport
	s.route.secret = cl.secret
	s.UpdateToken("rotated")
	if s.route.resolve(context.Background(), s.route.client(0), object{"messages": []any{}}) != "updated" {
		t.Fatal("fallback not refreshed")
	}
}
func TestGenerationOptionValidation(t *testing.T) {
	cl := fixture(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") })
	for _, bad := range []object{{"temperature": json.Number("-0.1")}, {"temperature": json.Number("2.1")}, {"max_tokens": json.Number("0")}, {"max_tokens": true}} {
		if _, err := cl.modelRoute(info{Model: bad}, "primary"); err == nil {
			t.Fatal("invalid model options")
		}
	}
}
func TestDraftStateIsLocalEvenWithUserVolume(t *testing.T) {
	c, _, _ := MountedFixture(t)
	if _, err := c.stateDir(); err != nil {
		t.Fatal(err)
	}
	c.Version = "draft"
	path, err := c.stateDir()
	must(t, err)
	if path != c.Root+"/openclaw-user/state" {
		t.Fatal("used persistent state")
	}
}
func TestModelStreamObservation(t *testing.T) {
	collected := make(chan []object, 1)
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		if len(r.Header.Get("Traceparent")) != 55 {
			t.Error("missing attempt parent")
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"private"}}]}`+"\n\ndata: "+`{"usage":{"prompt_tokens":11,"completion_tokens":5}}`+"\n\ndata: [DONE]\n\n")
	})
	p, url, key := startLocal(t, s)
	p.BindTrace("s", "00-11111111111111111111111111111111-2222222222222222-01")
	p.ObserveModels(func(rows []object) { collected <- rows })
	resp := post(t, url, key, "s", sample)
	_, e := io.Copy(io.Discard, resp.Body)
	must(t, e)
	select {
	case rows := <-collected:
		if len(rows) != 2 || rows[0]["name"] != "chat_model.generate" || rows[1]["name"] != "adapter.model.request" || rows[1]["parent_span_id"] != rows[0]["span_id"] || rows[0]["status"] != "OK" {
			t.Fatal("broken parentage")
		}
		a := rows[0]["attributes"].(object)
		if a["gen_ai.usage.input_tokens"] != int64(11) || a["gen_ai.usage.output_tokens"] != int64(5) || a["gen_ai.response.time_to_first_chunk"] == nil {
			t.Fatal("missing response telemetry")
		}
		b, _ := json.Marshal(rows)
		if strings.Contains(string(b), "private") {
			t.Fatal("response leaked")
		}
	default:
		t.Fatal("no spans")
	}
}

func TestAgentIdentityIsPlatformMetadata(t *testing.T) {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		d := basic()
		d["id"] = int64(9007199254740993)
		d["agent_name"] = " Agent "
		d["service_catalogue"] = "catalogue"
		d["updated_by"] = "author"
		respond(w, d)
	})
	s, e := cl.Sync(context.Background())
	must(t, e)
	if s.AgentIdentity() != (AgentIdentity{"9007199254740993", "Agent", "third_party", "catalogue", "author"}) {
		t.Fatal("snapshot metadata")
	}
	if subject(object{"id": true, "agent_id": "wrong"}).ID != "" {
		t.Fatal("untrusted identity")
	}
}
