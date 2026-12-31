package platform

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func runtimeSnapshot(t *testing.T, data object, handler http.HandlerFunc) Snapshot {
	t.Helper()
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/agents/app/") {
			respond(w, data)
			return
		}
		if handler == nil {
			t.Error("unexpected platform request")
			w.WriteHeader(500)
			return
		}
		handler(w, r)
	})
	cl.c.Engine = "opencode"
	data["runtime_mcp"] = true
	s, e := cl.Sync(context.Background())
	must(t, e)
	return s
}
func testTool(name, version string) object {
	return object{"name": name, "description": "test", "revision": version, "credential_type": "custom", "inputSchema": object{"type": "object", "properties": object{"id": object{"type": "integer"}}, "required": []string{"id"}}}
}
func TestBuiltinSessionIsolationAndSingleAttempt(t *testing.T) {
	var invokes int32
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		var req object
		if json.NewDecoder(r.Body).Decode(&req) != nil || r.Method != "POST" || req["version"] != "draft" || req["generation"] != float64(7) || len(req["call_id"].(string)) != 32 {
			t.Error("wrong platform binding")
		}
		switch r.URL.Path {
		case "/prefix" + discoveryPath:
			respond(w, object{"tools": []object{testTool("read", "v1")}})
		case "/prefix" + invokePath:
			if req["code"] != "read" || req["revision"] != "v1" || req["action"] != "invoke" || !strings.Contains(r.Header.Get("X-Bkapi-Authorization"), "rotated") {
				t.Error("wrong invocation")
			}
			if atomic.AddInt32(&invokes, 1) == 1 {
				http.Error(w, "private-error", 503)
				return
			}
			respond(w, object{"result": "result-ok"})
		default:
			t.Error("bad path")
		}
	})
	p, at := serveTools(t, s, builtinName)
	first, v := sendRPC(t, at, "", rpcInit, 200)
	other, _ := sendRPC(t, at, "", rpcInit, 200)
	if first == "" || first == other || !strings.Contains(v, "2025-03-26") {
		t.Fatal("session not isolated")
	}
	sendRPC(t, at, "", rpcList, 400)
	sendRPC(t, at, first, `{"jsonrpc":"2.0","method":"notifications/initialized"}`, 202)
	_, v = sendRPC(t, at, first, rpcList, 200)
	if !strings.Contains(v, "read") || strings.Contains(v, "credential_type") {
		t.Fatal("wrong descriptors")
	}
	sendRPC(t, at, first, rpcCall, 403)
	p.Bind("active")
	s.UpdateToken("rotated")
	for _, sid := range []string{other, first} {
		_, v = sendRPC(t, at, sid, rpcCall, 200)
		if !strings.Contains(v, `"isError":true`) || strings.Contains(v, "private-error") {
			t.Fatal("failed invocation exposed")
		}
	}
	if atomic.LoadInt32(&invokes) != 1 {
		t.Fatal("retried or unregistered")
	}
	_, v = sendRPC(t, at, first, rpcCall, 200)
	if !strings.Contains(v, "result-ok") {
		t.Fatal("missing result")
	}
	sendRPC(t, at, first, "", 204)
	sendRPC(t, at, first, rpcList, 404)
}
func TestBuiltinLRUAndProtocol(t *testing.T) {
	s := runtimeSnapshot(t, basic(), nil)
	p, at := serveTools(t, s, builtinName)
	first, _ := sendRPC(t, at, "", rpcInit, 200)
	for i := 0; i < 64; i++ {
		p.builtin.lookup(fmt.Sprint(i), true, false)
	}
	sendRPC(t, at, first, rpcList, 404)
	_, raw := sendRPC(t, at, "", `{"method":"initialize","method":"ping"}`, 200)
	if !strings.Contains(raw, "-32700") {
		t.Fatal("duplicate keys")
	}
}
func TestCatalogExpiryRequiresRediscovery(t *testing.T) {
	var requests int32
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasSuffix(r.URL.Path, discoveryPath) {
			t.Error("stale invocation")
			return
		}
		n := atomic.AddInt32(&requests, 1)
		if n == 2 {
			w.WriteHeader(403)
			return
		}
		respond(w, object{"tools": []object{testTool("read", fmt.Sprint(n))}})
	})
	session := &toolSession{route: s.route}
	ctx := context.Background()
	_, err := session.discover(ctx)
	must(t, err)
	session.expires = time.Time{}
	for i := 0; i < 2; i++ {
		if _, err = session.call(ctx, "read", object{"id": 1}); err == nil {
			t.Fatal("stale revision")
		}
	}
	if atomic.LoadInt32(&requests) != 3 {
		t.Fatal("cached failed refresh")
	}
}
func TestCatalogLargeAndReservedAliases(t *testing.T) {
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		tools := []object{testTool("tool_call", "r")}
		for i := 0; i < 20; i++ {
			tools = append(tools, testTool(fmt.Sprintf("read%d", i), "r"))
		}
		respond(w, object{"tools": tools})
	})
	ctx := context.Background()
	session := &toolSession{route: s.route}
	list, e := session.discover(ctx)
	must(t, e)
	if len(list) != 3 || list[0]["name"] != "tool_search" {
		t.Fatal("large catalog")
	}
	result, e := session.call(ctx, "tool_search", object{"query": "READ1"})
	must(t, e)
	if len(result.([]object)) != 11 {
		t.Fatal("search failed")
	}
	name := alias("tool_call")
	if !strings.HasPrefix(name, "aidev_alias_") || len(name) != 28 {
		t.Fatal("reserved collision")
	}
	_, e = session.call(ctx, "tool_describe", object{"tool_name": name})
	must(t, e)
	for _, args := range []object{{"tool_name": "read0", "arguments": object{}}, {"tool_name": "read1", "arguments": object{"id": 1, "extra": true}}} {
		if _, err := session.call(ctx, "tool_call", args); err == nil {
			t.Fatal("invalid arguments")
		}
	}
}
func TestKnowledgeBoundResources(t *testing.T) {
	data := basic()
	data["resources"] = []object{{"type": "knowledgebase", "id": 2}}
	data["knowledgebases"] = object{"items": []object{{"id": 1, "name": "forbidden"}, {"id": 2, "name": "allowed"}, {"id": 2, "name": "duplicate"}}, "scalar_expression": "a", "query": "override"}
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		var v object
		if json.NewDecoder(r.Body).Decode(&v) != nil || r.URL.Path != "/prefix"+knowledgePath || v["query"] != "question" || fmt.Sprint(v["knowledge_base_id"]) != "[2]" || v["filter"] == nil {
			t.Error("scope changed")
		}
		respond(w, object{"knowledge_qa_content": []string{"answer"}, "reference_documents": []object{{"metadata": object{"title": "document", "internal": "private"}}}})
	})
	session := &toolSession{route: s.route}
	ctx := context.Background()
	list, e := session.discover(ctx)
	must(t, e)
	desc := list[0]["description"].(string)
	if len(list) != 1 || strings.Contains(desc, "forbidden") || !strings.Contains(desc, "allowed") {
		t.Fatal("wrong scope")
	}
	if _, e = session.call(ctx, "knowledge_retrieval", object{"query": "q", "knowledge_base_id": 1}); e == nil {
		t.Fatal("accepted override")
	}
	v, e := session.call(ctx, "knowledge_retrieval", object{"query": "question"})
	must(t, e)
	if strings.Contains(fmt.Sprint(v), "private") || !strings.Contains(fmt.Sprint(v), "answer") {
		t.Fatal("wrong projection")
	}
}
func TestDirectGatewayParameters(t *testing.T) {
	target := object{"url": "https://192.0.2.1/api/{id}", "method": "GET"}
	props := object{"path__id": object{"type": "string"}, "query__limit": object{"type": "integer", "default": json.Number("2")}}
	for _, id := range []any{".", "..", "/other", "%2f", "?a=1", false} {
		if _, e := directRequest(context.Background(), target, props, object{"path__id": id}); e == nil {
			t.Fatal("unsafe path")
		}
	}
	req, e := directRequest(context.Background(), target, props, object{"path__id": "a b"})
	must(t, e)
	if req.URL.String() != "https://192.0.2.1/api/a%20b?limit=2" {
		t.Error("parameter mapping")
	}
}

func TestDirectToolCredentialScopeAndResponse(t *testing.T) {
	const trace = "00-11111111111111111111111111111111-2222222222222222-01"
	var n int32
	gateway := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Traceparent") != trace || r.Header.Get("Tracestate") != "vendor=origin" {
			t.Error("missing tool context")
		}
		var header, body object
		if json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &header) != nil || len(header) != 1 || header["access_token"] != "rotated" || r.Header.Get("X-Bk-Tenant-Id") != "tenant" || json.NewDecoder(r.Body).Decode(&body) != nil || body["value"] != "input" {
			t.Error("unsafe direct request")
		}
		switch atomic.AddInt32(&n, 1) {
		case 1:
			fmt.Fprint(w, "ok")
		case 2:
			fmt.Fprint(w, "rotated")
		case 3:
			http.Redirect(w, r, "/other", 307)
		}
	}))
	defer gateway.Close()
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasSuffix(r.URL.Path, discoveryPath) {
			t.Error("wrong invoke route")
			return
		}
		tool := testTool("write", "v1")
		tool["credential_type"] = "blueapps"
		tool["target"] = object{"url": "https://192.0.2.1/write", "method": "POST"}
		tool["inputSchema"] = object{"properties": object{"body__value": object{"type": "string"}}}
		respond(w, object{"tools": []object{tool}})
	})
	u, e := url.Parse(gateway.URL)
	must(t, e)
	s.route.transport = fixtureDial{gateway.Client().Transport, u.Host}
	session := &toolSession{route: s.route}
	ctx := context.WithValue(context.WithValue(context.Background(), turnParent{}, trace), turnState{}, "vendor=origin")
	list, e := session.discover(ctx)
	must(t, e)
	if strings.Contains(fmt.Sprint(list), "192.0.2.1") {
		t.Fatal("target exposed")
	}
	s.UpdateToken("rotated")
	for i := 0; i < 3; i++ {
		result, err := session.call(ctx, "write", object{"body__value": "input"})
		if i == 0 && (err != nil || result != "ok") || i > 0 && (err == nil || result != "") {
			t.Fatal("direct result policy")
		}
	}
	if atomic.LoadInt32(&n) != 3 {
		t.Fatal("unexpected retry")
	}
}

func TestRuntimeBindingRejectsInvalidData(t *testing.T) {
	for _, bad := range []object{{"resources": nil}, {"config_generation": 0}, {"config_generation": "7"}, {"knowledgebases": object{"items": []object{{"id": -1}}}}} {
		cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
			data := basic()
			data["runtime_mcp"] = true
			for k, v := range bad {
				data[k] = v
			}
			respond(w, data)
		})
		cl.c.Generation = 0
		cl.c.Engine = "opencode"
		if _, err := cl.Sync(context.Background()); err == nil {
			t.Fatal("accepted invalid runtime policy")
		}
	}
}

func TestDuplicateCatalogAndTruncation(t *testing.T) {
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		respond(w, object{"tools": []object{testTool("read", "v1"), testTool("read", "v2")}})
	})
	session := &toolSession{route: s.route}
	if _, err := session.discover(context.Background()); err == nil {
		t.Fatal("duplicate catalog")
	}
	v := toolContent(strings.Repeat("测", 65537), nil)
	text := v["content"].([]object)[0]["text"].(string)
	if strings.Count(text, "测") != 65536 || !strings.HasSuffix(text, "[结果已截断]") {
		t.Fatal("bad truncation")
	}
}
