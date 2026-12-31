package platform

import (
	"context"
	"encoding/json"
	"mime"
	"net/http"
	"strings"
	"sync"
	"unicode/utf8"
)

type discoveryObserver struct{}
type discoveryAttempt struct{}
type builtinServer struct {
	refs     *referenceScope
	route    *modelRoute
	mu       sync.Mutex
	sessions map[string]*toolSession
	order    []string
}

func (b *builtinServer) lookup(key string, create, remove bool) *toolSession {
	b.mu.Lock()
	defer b.mu.Unlock()
	s := b.sessions[key]
	if create {
		if s != nil {
			return nil
		}
		if len(b.order) >= 64 {
			delete(b.sessions, b.order[0])
			b.order = b.order[1:]
		}
		s = &toolSession{route: b.route, refs: b.refs}
		b.sessions[key] = s
	} else if s == nil {
		return nil
	} else {
		for i, k := range b.order {
			if k == key {
				b.order = append(b.order[:i], b.order[i+1:]...)
				break
			}
		}
	}
	if remove {
		delete(b.sessions, key)
	} else {
		b.order = append(b.order, key)
	}
	return s
}
func supported(v string) bool {
	switch v {
	case "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05":
		return true
	}
	return false
}
func validID(v any) bool {
	switch x := v.(type) {
	case string:
		return true
	case json.Number:
		return !strings.ContainsAny(x.String(), ".Ee")
	}
	return false
}
func reply(w http.ResponseWriter, id, v any) {
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(object{"jsonrpc": "2.0", "id": id, "result": v})
}
func toolContent(value any, err error) object {
	text, ok := value.(string)
	if !ok {
		raw, e := json.Marshal(value)
		if e != nil {
			err = e
		}
		text = string(raw)
	}
	if err != nil {
		text = "工具不可用、参数无效或调用失败，请检查权限及执行状态。"
	}
	if utf8.RuneCountInString(text) > 65536 {
		text = string([]rune(text)[:65536]) + "\n[结果已截断]"
	}
	return object{"isError": err != nil, "content": []object{{"type": "text", "text": text}}}
}
func (b *builtinServer) handle(w http.ResponseWriter, r *http.Request, p *ModelProxy) {
	sid := r.Header.Get("Mcp-Session-Id")
	if len(r.Header.Values("Mcp-Session-Id")) > 1 {
		w.WriteHeader(400)
		return
	}
	if r.Method == "DELETE" {
		if sid == "" {
			w.WriteHeader(400)
			return
		}
		if b.lookup(sid, false, true) == nil {
			w.WriteHeader(404)
			return
		}
		w.WriteHeader(204)
		return
	}
	if r.Method != "POST" {
		w.WriteHeader(405)
		return
	}
	media, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if media != "application/json" {
		w.WriteHeader(415)
		return
	}
	if v := r.Header.Get("Mcp-Protocol-Version"); v != "" && !supported(v) {
		w.WriteHeader(400)
		return
	}
	raw, err := readMCP(r)
	if err != nil {
		rpcError(w, 200, nil, -32700, "Parse error")
		return
	}
	var session *toolSession
	if r.Header.Values("Mcp-Session-Id") != nil {
		session = b.lookup(sid, false, false)
		if session == nil {
			w.WriteHeader(404)
			return
		}
	}
	m, _ := raw.(object)
	id, hasID := m["id"]
	method, ok := m["method"].(string)
	if !ok || m["jsonrpc"] != "2.0" {
		rpcError(w, 200, nil, -32600, "Invalid request")
		return
	}
	params, ok := m["params"].(object)
	if _, exists := m["params"]; exists && !ok {
		rpcError(w, 200, id, -32602, "Invalid params")
		return
	}
	if method == "initialize" && validID(id) {
		v, _ := params["protocolVersion"].(string)
		if !supported(v) {
			v = "2025-11-25"
		}
		key, e := nonce()
		if e != nil || b.lookup(key, true, false) == nil {
			w.WriteHeader(500)
			return
		}
		w.Header().Set("Mcp-Session-Id", key)
		reply(w, id, object{"protocolVersion": v, "serverInfo": object{"name": builtinName, "version": "1.0.0"}, "capabilities": object{"tools": object{}}})
		return
	}
	if session == nil {
		w.WriteHeader(400)
		return
	}
	if !hasID && strings.HasPrefix(method, "notifications/") {
		w.WriteHeader(202)
		return
	}
	if !validID(id) {
		rpcError(w, 200, nil, -32600, "Invalid request")
		return
	}
	switch method {
	case "ping":
		reply(w, id, object{})
	case "tools/list":
		ctx := r.Context()
		parent, _ := ctx.Value(turnParent{}).(string)
		submit, _ := ctx.Value(discoveryObserver{}).(func([]object))
		attempt := p.discovery.Begin(b.route.config.Engine, discoveryPath, parent, submit)
		list, e := session.discover(context.WithValue(ctx, discoveryAttempt{}, attempt))
		if e != nil {
			rpcError(w, 200, id, -32603, "Tool discovery failed")
			return
		}
		reply(w, id, object{"tools": list})
	case "tools/call":
		if !p.requestActive(r.Context()) {
			rpcError(w, 403, id, -32001, "No active turn for MCP request")
			return
		}
		name, ok := params["name"].(string)
		args := object{}
		if a, exists := params["arguments"]; exists && ok {
			args, ok = a.(object)
		}
		if !ok {
			rpcError(w, 200, id, -32602, "Invalid params")
			return
		}
		result, e := session.call(r.Context(), name, args)
		reply(w, id, toolContent(result, e))
	default:
		rpcError(w, 200, id, -32601, "Method not found")
	}
}
