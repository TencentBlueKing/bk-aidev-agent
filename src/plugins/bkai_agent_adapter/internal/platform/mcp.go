package platform

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
	"unicode/utf8"
)

const placeholder = "http://127.0.0.1:0/mcp"
const builtinName = "aidev_runtime"

type destination struct {
	legacy  bool
	target  string
	auth    bool
	allowed map[string]bool
}

func newDestination(s server) destination {
	d := destination{legacy: s.Transport == "sse", target: s.URL, auth: s.Credential == "blueapps"}
	if s.All != nil && !*s.All {
		d.allowed = map[string]bool{}
		for _, t := range s.Tools {
			if t.Name != "" {
				d.allowed[t.Name] = true
			}
		}
	}
	return d
}
func (c Config) authorizedOrigin(u *url.URL) bool {
	if u.Scheme != "https" && u.Scheme != "http" {
		return false
	}
	for _, raw := range append([]string{c.Endpoint}, c.AuthOrigins...) {
		v, err := url.Parse(raw)
		if err == nil && v.User == nil && sameOrigin(v, u) {
			return true
		}
	}
	return false
}
func sameOrigin(a, b *url.URL) bool {
	if a.Scheme != b.Scheme || a.User != nil || b.User != nil {
		return false
	}
	port := ":443"
	if a.Scheme == "http" {
		port = ":80"
	}
	return strings.EqualFold(strings.TrimSuffix(a.Host, port), strings.TrimSuffix(b.Host, port))
}
func nonce() (string, error) {
	var b [24]byte
	_, err := rand.Read(b[:])
	return hex.EncodeToString(b[:]), err
}
func (p *ModelProxy) installMCP(cfg object) error {
	p.routes = map[string]destination{}
	add := func(name string, d destination) error {
		path, err := nonce()
		if err != nil {
			return err
		}
		if p.route.config.Engine == "pi" || p.route.config.Engine == "hermes" {
			path = "/" + path[:32]
		} else {
			path = "/mcp/" + path
		}
		p.routes[path] = d
		section(section(section(cfg, "mcp"), "servers"), name)["url"] = "http://" + p.host + path
		return nil
	}
	for name, d := range p.route.mcp {
		if err := add(name, d); err != nil {
			return err
		}
	}
	if p.route.builtin != nil {
		p.builtin = &builtinServer{route: p.route, sessions: map[string]*toolSession{}}
		if len(p.route.builtin.options) > 0 {
			p.builtin.refs = &referenceScope{}
		}
		return add(builtinName, destination{})
	}
	return nil
}

// Reject duplicate keys at every nesting level before authorization. Forward
// only the parsed representation, so policy and upstream see the same call.
func parsePayload(raw []byte) (any, error) {
	if !utf8.Valid(raw) {
		return nil, invalid
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	v, err := readValue(d, 0)
	if err != nil || d.Decode(new(any)) != io.EOF {
		return nil, invalid
	}
	return v, nil
}
func readValue(d *json.Decoder, depth int) (any, error) {
	if depth > 96 {
		return nil, invalid
	}
	tok, err := d.Token()
	if err != nil {
		return nil, invalid
	}
	switch tok {
	case json.Delim('{'):
		m := object{}
		for d.More() {
			k, e := d.Token()
			key, ok := k.(string)
			if e != nil || !ok {
				return nil, invalid
			}
			if _, seen := m[key]; seen {
				return nil, invalid
			}
			m[key], err = readValue(d, depth+1)
			if err != nil {
				return nil, err
			}
		}
		_, err = d.Token()
		return m, err
	case json.Delim('['):
		a := []any{}
		for d.More() {
			v, e := readValue(d, depth+1)
			if e != nil {
				return nil, e
			}
			a = append(a, v)
		}
		_, err = d.Token()
		return a, err
	}
	return tok, nil
}
func rpcError(w http.ResponseWriter, status int, id any, code int, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(object{"jsonrpc": "2.0", "id": id, "error": object{"code": code, "message": msg}})
}
func discoveryOnly(r *http.Request) bool {
	payload, ok := r.Context().Value(scopePayload{}).(scopePayload)
	if !ok {
		return false
	}
	items, ok := payload.body.([]any)
	if !ok {
		items = []any{payload.body}
	}
	for _, v := range items {
		m, _ := v.(object)
		if !discoveryMethod(m["method"]) {
			return false
		}
	}
	return len(items) > 0
}
func discoveryMethod(method any) bool {
	switch method {
	case "initialize", "notifications/initialized", "ping", "tools/list", "resources/list", "prompts/list":
		return true
	}
	return false
}
func (d destination) permit(w http.ResponseWriter, v any, active bool) bool {
	items, ok := v.([]any)
	if !ok {
		items = []any{v}
	}
	if len(items) == 0 {
		rpcError(w, 403, nil, -32600, "Invalid batch")
		return false
	}
	for _, item := range items {
		m, _ := item.(object)
		method, _ := m["method"].(string)
		if !active && !discoveryMethod(method) {
			rpcError(w, 403, m["id"], -32001, "No active turn for MCP request")
			return false
		}
		if method == "tools/call" && d.allowed != nil {
			params, _ := m["params"].(object)
			name, _ := params["name"].(string)
			if !d.allowed[name] {
				rpcError(w, 403, m["id"], -32602, "MCP tool is not allowed for this agent")
				return false
			}
		}
	}
	return true
}
func (p *ModelProxy) handleMCP(w http.ResponseWriter, r *http.Request, d destination) {
	if r.Host != p.host || r.Header.Values("Origin") != nil || r.URL.RawQuery != "" || r.URL.ForceQuery {
		w.WriteHeader(403)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	if d.target == "" {
		p.builtin.handle(w, r, p)
		return
	}
	var body []byte
	switch r.Method {
	case "GET", "DELETE":
		if r.ContentLength != 0 {
			w.WriteHeader(400)
			return
		}
	case "POST":
		v, err := readMCP(r)
		if err != nil {
			rpcError(w, 403, nil, -32700, "Invalid JSON payload")
			return
		}
		if !d.permit(w, v, p.requestActive(r.Context())) {
			return
		}
		body, err = json.Marshal(v)
		if err != nil {
			w.WriteHeader(400)
			return
		}
	default:
		w.WriteHeader(405)
		return
	}
	ctx := r.Context()
	client := p.client
	legacy := d.legacy && r.Method == "GET"
	if tr, ok := client.Transport.(idleTransport); ok {
		transport := tr.base
		if !legacy {
			transport = idleTransport{transport, 120 * time.Second}
		}
		client = &http.Client{Transport: transport, CheckRedirect: client.CheckRedirect}
	}
	req, err := http.NewRequestWithContext(ctx, r.Method, d.target, bytes.NewReader(body))
	if err != nil {
		w.WriteHeader(502)
		return
	}
	for _, k := range []string{"Accept", "Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Last-Event-ID"} {
		if value := r.Header.Get(k); value != "" {
			req.Header.Set(k, value)
		}
	}
	req.Header.Set("Accept-Encoding", "identity")
	if d.auth {
		token, _ := p.route.token.Load().(string)
		if token == "" {
			w.WriteHeader(403)
			return
		}
		injectParent(req)
		setToolAuth(req, p.route.config.Tenant, token)
	}
	resp, err := client.Do(req)
	if err != nil {
		w.WriteHeader(502)
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode/100 == 3 {
		w.WriteHeader(502)
		return
	}
	for _, k := range []string{"Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Retry-After"} {
		if value := resp.Header.Get(k); value != "" {
			w.Header().Set(k, value)
		}
	}
	w.WriteHeader(resp.StatusCode)
	f, _ := w.(http.Flusher)
	if f != nil {
		f.Flush()
	}
	if legacy && resp.StatusCode == 200 {
		if err = p.relayLegacy(w, resp.Body, d); err != nil {
			panic(http.ErrAbortHandler)
		}
		return
	}
	buf := make([]byte, 32768)
	for {
		n, e := resp.Body.Read(buf)
		if n > 0 {
			if _, err = w.Write(buf[:n]); err != nil {
				return
			}
			if f != nil {
				f.Flush()
			}
		}
		if e == io.EOF {
			return
		}
		if e != nil {
			panic(http.ErrAbortHandler)
		}
	}
}
func readMCP(r *http.Request) (any, error) {
	if v, ok := r.Context().Value(scopePayload{}).(scopePayload); ok {
		return v.body, nil
	}
	b, err := io.ReadAll(io.LimitReader(r.Body, (16<<20)+1))
	if err != nil || len(b) > 16<<20 {
		return nil, invalid
	}
	return parsePayload(b)
}
func (p *ModelProxy) active() bool { s, _ := p.session.Load().(string); return s != "" }
func setToolAuth(r *http.Request, tenant, token string) {
	b, _ := json.Marshal(object{"access_token": token})
	r.Header.Set("X-Bkapi-Authorization", string(b))
	r.Header.Set("X-Bk-Tenant-Id", tenant)
}
