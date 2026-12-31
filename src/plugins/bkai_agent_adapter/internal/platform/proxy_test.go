package platform

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httptrace"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func snapshotForProxy(t *testing.T, handler http.HandlerFunc) Snapshot {
	t.Helper()
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["model"] = object{"llm_code": "primary", "fallback_model": "secondary", "fallback_vision_model": "vision", "max_tokens": 120, "temperature": 0.25}
		respond(w, data)
	})
	cl.c.Version = "v1"
	cl.c.Engine = "opencode"
	cl.c.PlatformModel = true
	cl.c.Native = object{"model": object{"base_url": "https://gateway.example/v1"}}
	snap, err := cl.Sync(context.Background())
	must(t, err)
	upstream := httptest.NewTLSServer(handler)
	t.Cleanup(upstream.Close)
	snap.route.endpoint = upstream.URL + "/v1"
	snap.route.transport = upstream.Client().Transport
	return snap
}

func startLocal(t *testing.T, s Snapshot) (*ModelProxy, string, string) {
	t.Helper()
	active, p, err := s.StartProxy(context.Background())
	must(t, err)
	t.Cleanup(p.Close)
	path := active.Environment["OPENCODE_CONFIG"]
	if path == s.Environment["OPENCODE_CONFIG"] {
		t.Fatal("shared profile overwritten")
	}
	b, err := os.ReadFile(path)
	must(t, err)
	if bytes.Contains(b, []byte("test-token")) || bytes.Contains(b, []byte("test-secret")) || bytes.Contains(b, []byte("gateway.example")) {
		t.Fatal("upstream credentials or address leaked")
	}
	var cfg object
	must(t, json.Unmarshal(b, &cfg))
	settings := cfg["providers"].(object)["bkaidev"].(object)["settings"].(object)
	return p, settings["baseURL"].(string), settings["apiKey"].(string)
}

func post(t *testing.T, url, key, session, raw string) *http.Response {
	t.Helper()
	req, err := http.NewRequest("POST", url+"/chat/completions", strings.NewReader(raw))
	must(t, err)
	req.Header.Set("Authorization", "Bearer "+key)
	req.Header.Set("X-Bkapi-Authorization", "untrusted")
	if session != "" {
		req.Header.Set("X-Opencode-Session-Id", session)
	}
	resp, err := (&http.Client{Timeout: 5 * time.Second}).Do(req)
	must(t, err)
	t.Cleanup(func() { resp.Body.Close() })
	return resp
}

const sample = `{"model":"bkaidev/primary","messages":[{"role":"user","content":"text"}],"fallback_model":"untrusted","max_completion_tokens":50,"temperature":1}`

func TestProxyIsolationAndRotation(t *testing.T) {
	var calls int32
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt32(&calls, 1)
		token := "test-token"
		if n == 2 {
			token = "rotated"
		}
		var auth map[string]string
		if json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &auth) != nil || len(auth) != 2 || auth["access_token"] != token || auth["bk_app_code"] != "app" || r.Header.Get("Authorization") != "Bearer "+token || r.Header.Get("X-Bk-Tenant-Id") != "tenant" {
			t.Error("invalid gateway headers")
		}
		var b object
		if json.NewDecoder(r.Body).Decode(&b) != nil || b["model"] != "primary" || b["max_tokens"] != float64(120) || b["temperature"] != 0.25 || b["fallback_model"] != nil || b["max_completion_tokens"] != nil {
			t.Error("policy not enforced")
		}
		io.WriteString(w, "ok")
	})
	p, url, key := startLocal(t, s)
	other, _, otherKey := startLocal(t, s)
	if p.dir == other.dir || key == otherKey {
		t.Fatal("shared turn credentials")
	}
	if post(t, url, key, "", sample).StatusCode != 403 {
		t.Fatal("inactive proxy")
	}
	p.Bind("session")
	if post(t, url, otherKey, "session", sample).StatusCode != 403 {
		t.Fatal("foreign bearer")
	}
	conflict, err := http.NewRequest("POST", url+"/chat/completions", strings.NewReader(sample))
	must(t, err)
	conflict.Header.Set("Authorization", "Bearer "+key)
	conflict.Header.Set("X-AIDev-Runtime-Session", "foreign")
	resp, err := http.DefaultClient.Do(conflict)
	must(t, err)
	resp.Body.Close()
	if resp.StatusCode != 400 {
		t.Fatal("foreign session")
	}
	if post(t, url, key, "", `{"model":"secondary"}`).StatusCode != 403 {
		t.Fatal("direct fallback")
	}
	for i := 0; i < 2; i++ {
		if i == 1 {
			s.UpdateToken("rotated")
		}
		resp := post(t, url, key, "session", sample)
		data, err := io.ReadAll(resp.Body)
		must(t, err)
		if string(data) != "ok" {
			t.Fatal("forward failed")
		}
	}
	if atomic.LoadInt32(&calls) != 2 {
		t.Fatal("unexpected requests")
	}
	p.Close()
	if _, err := os.Stat(p.dir); !os.IsNotExist(err) {
		t.Fatal("profile retained")
	}
	if _, err := os.Stat(filepath.Join(s.Path, "opencode.json")); err != nil {
		t.Fatal(err)
	}
}

func TestFallbackPolicy(t *testing.T) {
	for _, tc := range []struct {
		status int
		body   string
		want   bool
	}{
		{429, `{"error":{"code":"42903"}}`, true},
		{429, `{"error":{"type":"provider_rate_limited","reason":"queue_full"}}`, true},
		{429, `{"error":{"message":"queue_full"}}`, false},
		{503, `{"error":{"code":42901}}`, false},
		{502, `{"error":{"type":"provider_quota_unavailable"}}`, false},
		{504, "timeout", true}, {403, "", false}, {500, strings.Repeat("x", 16385), false},
	} {
		if retryable(tc.status, []byte(tc.body)) != tc.want {
			t.Error(tc.status)
		}
	}
	messages := []any{object{"role": "tool", "content": []any{object{"type": "image_url"}}}}
	if compatible(object{"messages": messages}, object{"support_tools": true}) || compatible(object{"messages": messages}, object{"support_vision": true}) {
		t.Fatal("missing capability")
	}
}

func TestProxyFallbackAndCatalog(t *testing.T) {
	for _, supported := range []bool{true, false} {
		var calls int32
		s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
			atomic.AddInt32(&calls, 1)
			if r.URL.Path == "/v1/models" {
				json.NewEncoder(w).Encode(object{"data": []object{{"id": "secondary", "property": object{"support_tools": supported}}}})
				return
			}
			switch r.Header.Get("X-Model-Name") {
			case "primary":
				w.WriteHeader(503)
				io.WriteString(w, "original")
			case "secondary":
				io.WriteString(w, "recovered")
			default:
				t.Error("unexpected model")
			}
		})
		p, url, key := startLocal(t, s)
		p.Bind("session")
		resp := post(t, url, key, "", `{"model":"primary","messages":[{"role":"tool"}]}`)
		raw, err := io.ReadAll(resp.Body)
		must(t, err)
		if supported {
			if resp.StatusCode != 200 || string(raw) != "recovered" || atomic.LoadInt32(&calls) != 3 {
				t.Fatal("fallback failed")
			}
		} else if resp.StatusCode != 503 || string(raw) != "original" || atomic.LoadInt32(&calls) != 2 {
			t.Fatal("original error lost")
		}
	}
}

func TestStreamDisconnectNeverReplays(t *testing.T) {
	var calls int32
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		w.Header().Set("Content-Type", "text/event-stream")
		w.Header().Set("Content-Length", "500")
		io.WriteString(w, "data: first\n\n")
		w.(http.Flusher).Flush()
	})
	p, url, key := startLocal(t, s)
	p.Bind("s")
	resp := post(t, url, key, "", sample)
	raw, err := io.ReadAll(resp.Body)
	if err == nil || string(raw) != "data: first\n\n" || atomic.LoadInt32(&calls) != 1 {
		t.Fatal("interrupted stream replayed or hidden")
	}
}

func TestGatewayRejectsRedirect(t *testing.T) {
	var requests int32
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&requests, 1)
		http.Redirect(w, r, "/private", 307)
	})
	p, url, key := startLocal(t, s)
	p.Bind("s")
	if post(t, url, key, "", sample).StatusCode != 502 || atomic.LoadInt32(&requests) != 1 {
		t.Fatal("followed redirect")
	}
}

type timeoutReader struct{}

func (timeoutReader) Read([]byte) (int, error) { return 0, os.ErrDeadlineExceeded }

type timeoutTransport struct{ http.RoundTripper }

func (tr timeoutTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.Header.Get("X-Model-Name") == "primary" {
		return &http.Response{StatusCode: 200, Header: http.Header{}, Body: io.NopCloser(timeoutReader{}), Request: r}, nil
	}
	return tr.RoundTripper.RoundTrip(r)
}

func TestFirstByteTimeoutSwitchesBeforeCommit(t *testing.T) {
	var calls int32
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		if r.URL.Path == "/v1/models" {
			io.WriteString(w, `{"data":[{"id":"secondary"}]}`)
			return
		}
		if r.Header.Get("X-Model-Name") != "secondary" {
			t.Error("wrong fallback")
		}
		w.WriteHeader(201)
		io.WriteString(w, "recovered")
	})
	s.route.transport = timeoutTransport{s.route.transport}
	p, url, key := startLocal(t, s)
	p.Bind("s")
	resp := post(t, url, key, "", sample)
	raw, err := io.ReadAll(resp.Body)
	must(t, err)
	if resp.StatusCode != 201 || string(raw) != "recovered" || atomic.LoadInt32(&calls) != 2 {
		t.Error("premature response or repeated fallback")
	}
}

func TestProxyCloseCancelsPendingRequest(t *testing.T) {
	started, done := make(chan struct{}), make(chan struct{})
	var calls int32
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		if atomic.AddInt32(&calls, 1) != 1 {
			t.Error("cancelled request retried")
			return
		}
		io.Copy(io.Discard, r.Body)
		close(started)
		select {
		case <-r.Context().Done():
			close(done)
		case <-time.After(4 * time.Second):
			t.Error("upstream still active")
		}
	})
	p, url, key := startLocal(t, s)
	p.Bind("turn")
	req, err := http.NewRequest("POST", url+"/chat/completions", strings.NewReader(sample))
	must(t, err)
	req.Header.Set("Authorization", "Bearer "+key)
	returned := make(chan struct{})
	go func() {
		defer close(returned)
		resp, err := (&http.Client{Timeout: 5 * time.Second}).Do(req)
		if err == nil {
			resp.Body.Close()
		}
	}()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("no request")
	}
	p.Close()
	for _, signal := range []chan struct{}{returned, done} {
		select {
		case <-signal:
		case <-time.After(2 * time.Second):
			t.Fatal("request not cancelled")
		}
	}
	if atomic.LoadInt32(&calls) != 1 {
		t.Error("unexpected retry")
	}
}

func TestProxyTraceScopedToTurn(t *testing.T) {
	got := make(chan string, 2)
	s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
		got <- r.Header.Get("Traceparent") + "|" + r.Header.Get("Tracestate")
		w.Write([]byte("ok"))
	})
	p, url, key := startLocal(t, s)
	defer p.Close()
	const parent = "00-11111111111111111111111111111111-2222222222222222-01"
	p.BindTrace("first", parent)
	p.BindState("vendor=first")
	resp := post(t, url, key, "first", sample)
	if _, e := io.Copy(io.Discard, resp.Body); e != nil {
		t.Fatal(e)
	}
	if resp.StatusCode != 200 || <-got != parent+"|vendor=first" {
		t.Fatal("missing parent")
	}
	must(t, p.EndPrompt())
	if !p.Park() || !p.Resume(s) {
		t.Fatal("not reusable")
	}
	p.Bind("second")
	if post(t, url, key, "second", sample).StatusCode != 200 || <-got != "|" {
		t.Fatal("cross-turn trace")
	}
}

type handshakeFailure struct {
	http.RoundTripper
	acquired bool
}

func (tr handshakeFailure) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.Header.Get("X-Model-Name") == "primary" {
		e := errors.New("handshake error")
		if trace := httptrace.ContextClientTrace(r.Context()); trace != nil {
			trace.TLSHandshakeDone(tls.ConnectionState{}, e)
			if tr.acquired {
				trace.GotConn(httptrace.GotConnInfo{})
			}
		}
		return nil, e
	}
	return tr.RoundTripper.RoundTrip(r)
}
func TestTLSFallbackOnlyBeforeConnection(t *testing.T) {
	for _, acquired := range []bool{true, false} {
		s := snapshotForProxy(t, func(w http.ResponseWriter, r *http.Request) {
			if acquired || r.TLS == nil {
				t.Error("unsafe retry")
			}
			if r.URL.Path == "/v1/models" {
				io.WriteString(w, `{"data":[{"id":"secondary"}]}`)
				return
			}
			if r.Header.Get("X-Model-Name") != "secondary" {
				t.Error("wrong retry model")
			}
			io.WriteString(w, "ok")
		})
		s.route.transport = handshakeFailure{s.route.transport, acquired}
		p, at, key := startLocal(t, s)
		p.Bind("active")
		resp := post(t, at, key, "active", sample)
		if resp.StatusCode != map[bool]int{true: 502, false: 200}[acquired] {
			t.Fatal("wrong fallback", acquired, resp.StatusCode)
		}
	}
}
