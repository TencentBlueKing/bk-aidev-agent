package platform

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func serveTools(t *testing.T, s Snapshot, name string) (*ModelProxy, string) {
	t.Helper()
	active, p, err := s.StartProxy(context.Background())
	must(t, err)
	t.Cleanup(p.Close)
	raw, err := os.ReadFile(active.Environment["OPENCODE_CONFIG"])
	must(t, err)
	for _, sensitive := range []string{"test-secret", "test-token", "192.0.2.1", placeholder} {
		if strings.Contains(string(raw), sensitive) {
			t.Fatal("unsafe profile")
		}
	}
	var cfg object
	must(t, json.Unmarshal(raw, &cfg))
	endpoint := cfg["mcp"].(object)["servers"].(object)[name].(object)["url"].(string)
	if !strings.HasPrefix(endpoint, "http://127.0.0.1:") {
		t.Fatal("not local")
	}
	return p, endpoint
}
func sendRPC(t *testing.T, at, sid, body string, status int) (string, string) {
	t.Helper()
	method := "POST"
	if body == "" {
		method = "DELETE"
	}
	req, e := http.NewRequest(method, at, strings.NewReader(body))
	must(t, e)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer untrusted")
	req.Header.Set("X-Bkapi-Authorization", "untrusted")
	if sid != "" {
		req.Header.Set("Mcp-Session-Id", sid)
	}
	resp, e := (&http.Client{Timeout: 3 * time.Second}).Do(req)
	must(t, e)
	defer resp.Body.Close()
	raw, e := io.ReadAll(resp.Body)
	must(t, e)
	if resp.StatusCode != status {
		t.Fatalf("status %d wanted %d", resp.StatusCode, status)
	}
	if resp.Header.Get("Set-Cookie") != "" {
		t.Error("unsafe response headers")
	}
	return resp.Header.Get("Mcp-Session-Id"), string(raw)
}
func remoteFixture(t *testing.T) *Client {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["mcps"] = []object{{"mcp_code": "docs", "status": "ready", "url": "https://192.0.2.1/mcp", "credential_type": "blueapps", "is_selected_all": false, "selected_tools": []object{{"tool_name": "read"}}}}
		respond(w, data)
	})
	cl.c.Engine = "opencode"
	return cl
}

const rpcList = `{"jsonrpc":"2.0","id":2,"method":"tools/list"}`
const rpcInit = `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}`
const rpcCall = `{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"read","arguments":{"id":1}}}`

func TestMCPOriginRestriction(t *testing.T) {
	cl := remoteFixture(t)
	for _, origin := range []string{"http://192.0.2.1", "https://192.0.2.1:444", "https://192.0.2.10"} {
		cl.c.AuthOrigins = []string{origin}
		if _, err := cl.Sync(context.Background()); err == nil {
			t.Fatal("allowed wrong origin")
		}
	}
	cl.c.AuthOrigins = []string{"https://192.0.2.1:443"}
	s, err := cl.Sync(context.Background())
	must(t, err)
	raw, err := os.ReadFile(s.Environment["OPENCODE_CONFIG"])
	must(t, err)
	if !strings.Contains(string(raw), placeholder) || strings.Contains(string(raw), "192.0.2.1") {
		t.Fatal("unsafe persistent profile")
	}
}
func TestMCPPolicyAndCredentialRotation(t *testing.T) {
	cl := remoteFixture(t)
	cl.c.AuthOrigins = []string{"https://192.0.2.1"}
	s, e := cl.Sync(context.Background())
	must(t, e)
	var calls int32
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt32(&calls, 1)
		token := "test-token"
		if n > 1 {
			token = "rotated"
		}
		var h object
		if json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &h) != nil || len(h) != 1 || h["access_token"] != token || r.Header.Get("X-Bk-Tenant-Id") != "tenant" || r.Header.Get("Authorization") != "" {
			t.Error("bad auth")
		}
		w.Header().Set("Set-Cookie", "private")
		w.Header().Set("Mcp-Session-Id", "session")
		if n == 3 {
			http.Redirect(w, r, "/other", 307)
			return
		}
		io.WriteString(w, "ok")
	}))
	defer up.Close()
	d := s.route.mcp["docs"]
	d.target = up.URL
	s.route.mcp["docs"] = d
	s.route.transport = up.Client().Transport
	p, at := serveTools(t, s, "docs")
	sendRPC(t, at, "", rpcCall, 403)
	sid, _ := sendRPC(t, at, "", rpcList, 200)
	if sid != "session" {
		t.Fatal("session header lost")
	}
	p.Bind("s")
	for _, input := range []string{strings.Replace(rpcCall, "read", "write", 1), "[" + rpcCall + "," + strings.Replace(rpcCall, "read", "write", 1) + "]", strings.Replace(rpcCall, `"name"`, `"name":"write","na\u006de"`, 1), rpcCall + rpcList} {
		sendRPC(t, at, sid, input, 403)
	}
	sendRPC(t, at+"?a=1", sid, rpcCall, 403)
	s.UpdateToken("rotated")
	sendRPC(t, at, sid, rpcCall, 200)
	sendRPC(t, at, sid, rpcCall, 502)
	if atomic.LoadInt32(&calls) != 3 {
		t.Fatal("unexpected upstream calls")
	}
}
func TestStrictMCPJSON(t *testing.T) {
	for _, v := range []string{"", `{"a":{"k":null,"k":2}}`, strings.Repeat("[", 120) + strings.Repeat("]", 120), string([]byte{0xff}), "{}{}"} {
		if _, err := parsePayload([]byte(v)); err == nil {
			t.Fatal("ambiguous request accepted")
		}
	}
	if _, err := parsePayload([]byte("[" + rpcList + "," + rpcCall + "]")); err != nil {
		t.Fatal(err)
	}
}
func TestEmptySelectionDeniesEveryTool(t *testing.T) {
	d := newDestination(server{All: new(bool)})
	v, e := parsePayload([]byte(rpcCall))
	must(t, e)
	w := httptest.NewRecorder()
	if d.permit(w, v, true) || w.Code != 403 {
		t.Fatal("empty selection expanded")
	}
}

func TestNonBlueappsMCPNeverForwardsCredentials(t *testing.T) {
	cl := remoteFixture(t)
	cl.c.AuthOrigins = []string{"https://192.0.2.1"}
	s, err := cl.Sync(context.Background())
	must(t, err)
	var calls int32
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		for _, key := range []string{"Authorization", "Cookie", "X-Bkapi-Authorization", "X-Bk-Tenant-Id", "X-AIDev-Runtime-Session"} {
			if len(r.Header.Values(key)) != 0 {
				t.Error("unexpected header", key)
			}
		}
		if r.Header.Get("Mcp-Session-Id") != "mcp-session" {
			t.Error("lost protocol session")
		}
		w.WriteHeader(200)
	}))
	defer up.Close()
	s.route.transport = up.Client().Transport
	s.route.mcp["docs"] = newDestination(server{URL: up.URL})
	p, at := serveTools(t, s, "docs")
	p.Bind("s")
	sendRPC(t, at, "mcp-session", rpcCall, 200)
	s.UpdateToken("rotated")
	sendRPC(t, at, "mcp-session", rpcCall, 200)
	if atomic.LoadInt32(&calls) != 2 {
		t.Fatal("unexpected upstream count")
	}
}
