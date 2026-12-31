package platform

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"aidev/adapter/internal/protocol"
)

const traceA = "00-11111111111111111111111111111111-aaaaaaaaaaaaaaaa-01"
const traceB = "00-22222222222222222222222222222222-bbbbbbbbbbbbbbbb-01"

func TestGatewayBindingIsolation(t *testing.T) {
	_, s := OpenClawFixture(t)
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, e := io.ReadAll(r.Body)
		if e != nil {
			t.Error(e)
		}
		io.WriteString(w, r.Header.Get("Traceparent")+" "+r.Header.Get("X-Model-Name")+" "+string(raw))
	}))
	defer up.Close()
	s.route.transport = up.Client().Transport
	s.route.endpoint = up.URL
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	a, b := p.GatewayTurn(), p.GatewayTurn()
	a.BindModel("a", traceA, "workspace-one", "one")
	b.BindModel("b", traceB, "workspace-two", "two")
	request := func(session, trace string, code int) string {
		t.Helper()
		req := httptest.NewRequest("POST", "http://"+p.host+"/v1/chat/completions", strings.NewReader(`{"model":"primary","messages":[{"role":"user","content":"text"}]}`))
		req.Header.Set("Authorization", "Bearer "+p.key)
		if session != "" {
			req.Header.Set("X-AIDev-Runtime-Session", session)
		}
		if trace != "" {
			req.Header.Set("Traceparent", trace)
		}
		w := httptest.NewRecorder()
		p.ServeHTTP(w, req)
		if w.Code != code {
			t.Fatalf("status %d expected %d", w.Code, code)
		}
		return w.Body.String()
	}
	if out := request("a", "", 200); !strings.HasPrefix(out, traceA+" one ") || !strings.Contains(out, "workspace-one") || strings.Contains(out, "workspace-two") {
		t.Fatal("session selection")
	}
	if out := request("", strings.Replace(traceB, "bbbbbbbbbbbbbbbb", "cccccccccccccccc", 1), 200); !strings.HasPrefix(out, traceB+" two ") || !strings.Contains(out, "workspace-two") || strings.Contains(out, "workspace-one") {
		t.Fatal("trace selection")
	}
	request("", "", 400)
	request("a", traceB, 400)
	request("", "bad", 400)
	b.BindTrace("b", traceA)
	request("", traceA, 400)
	must(t, a.EndPrompt())
	if p.ReleaseGatewayTurn(a) {
		t.Fatal("drained too soon")
	}
	request("", "", 400)
	request("a", "", 400)
	request("b", "", 200)
	must(t, b.EndPrompt())
	if !p.ReleaseGatewayTurn(b) || !p.Park() {
		t.Fatal("failed to drain")
	}
	request("b", "", 400)
}

func TestGatewayKnowledgeIsolation(t *testing.T) {
	s := runtimeSnapshot(t, withKnowledge(), func(w http.ResponseWriter, r *http.Request) {
		respond(w, object{"knowledge_content": []string{"text"}})
	})
	p, at := serveTools(t, s, builtinName)
	sid, _ := sendRPC(t, at, "", rpcInit, 200)
	a, b := p.GatewayTurn(), p.GatewayTurn()
	counts := [2]int{}
	for i, turn := range []*ModelProxy{a, b} {
		index := i
		_, e := turn.KnowledgePrompt("question", func(protocol.Event) error { counts[index]++; return nil })
		must(t, e)
	}
	a.BindTrace("a", traceA)
	b.BindTrace("b", traceB)
	invoke := func(key, session string, code int) {
		t.Helper()
		req := httptest.NewRequest("POST", at, strings.NewReader(searchRPC(key, "query")))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Mcp-Session-Id", sid)
		if session != "" {
			req.Header.Set("X-AIDev-Runtime-Session", session)
		}
		w := httptest.NewRecorder()
		p.ServeHTTP(w, req)
		if w.Code != code {
			t.Fatalf("wrong code %d", w.Code)
		}
	}
	invoke(a.builtin.refs.key, "", 403)
	invoke(a.builtin.refs.key, "b", 200)
	if counts != [2]int{} {
		t.Fatal("cross-session callback")
	}
	invoke(a.builtin.refs.key, "a", 200)
	if counts[0] < 2 || counts[1] != 0 {
		t.Fatal("missing isolated events", counts)
	}
	must(t, a.EndPrompt())
	p.ReleaseGatewayTurn(a)
	invoke(a.builtin.refs.key, "a", 403)
	invoke(b.builtin.refs.key, "b", 200)
	if counts[1] < 2 {
		t.Fatal("second session lost")
	}
	must(t, b.EndPrompt())
	p.ReleaseGatewayTurn(b)
}

type waitingModel struct{ started chan string }

func (w waitingModel) RoundTrip(r *http.Request) (*http.Response, error) {
	w.started <- r.Header.Get("X-Model-Name")
	<-r.Context().Done()
	return nil, r.Context().Err()
}

func TestReleaseCancelsOnlyOwnGatewayCalls(t *testing.T) {
	_, s := OpenClawFixture(t)
	waiting := waitingModel{make(chan string, 2)}
	s.route.transport = waiting
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer p.Close()
	defer cancel()
	a, b := p.GatewayTurn(), p.GatewayTurn()
	a.BindModel("a", traceA, "", "one")
	b.BindModel("b", traceB, "", "two")
	done := make(chan string, 2)
	for _, session := range []string{"a", "b"} {
		req := httptest.NewRequest("POST", "http://"+p.host+"/v1/chat/completions", strings.NewReader(`{"model":"primary","messages":[]}`)).WithContext(ctx)
		req.Header.Set("Authorization", "Bearer "+p.key)
		req.Header.Set("X-AIDev-Runtime-Session", session)
		go func(s string) { p.ServeHTTP(httptest.NewRecorder(), req); done <- s }(session)
	}
	for i := 0; i < 2; i++ {
		select {
		case <-waiting.started:
		case <-ctx.Done():
			t.Fatal("no upstream request")
		}
	}
	for _, v := range []struct {
		session string
		turn    *ModelProxy
	}{{"b", b}, {"a", a}} {
		must(t, v.turn.EndPrompt())
		p.ReleaseGatewayTurn(v.turn)
		select {
		case id := <-done:
			if id != v.session {
				t.Fatal("cancelled another turn")
			}
		case <-ctx.Done():
			t.Fatal("release left a pending handler")
		}
	}
}
