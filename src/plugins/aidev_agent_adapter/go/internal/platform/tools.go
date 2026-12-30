package platform

import (
	"aidev/adapter/internal/telemetry"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const discoveryPath = "/openapi/aidev/agents/v1/runtime/tools/"
const invokePath = "/bkaidev/scene/tool_proxy/tool_proxy/runtime/tools/"
const knowledgePath = "/openapi/aidev/resource/v1/knowledgebase/query/"

var discoveryUnavailable = errors.New("tool discovery unavailable")

func discoveryOutage(status int, raw []byte) bool {
	if status != 502 && status != 503 && status != 504 {
		return false
	}
	// A gateway error can still carry an explicit authorization rejection.
	// Never treat a malformed structured error as a transport failure.
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || trimmed[0] != '{' && trimmed[0] != '[' {
		return true
	}
	parsed, err := parsePayload(trimmed)
	if err != nil {
		return false
	}
	payload, ok := parsed.(object)
	if !ok {
		return false
	}
	nested, _ := payload["error"].(object)
	for _, code := range []any{nested["code"], payload["code"]} {
		switch code {
		case nil, "INTERNAL", "UNKNOWN", "REQUEST_TIMEOUT":
		default:
			return false
		}
	}
	return true
}

func (r *modelRoute) postTool(ctx context.Context, path string, params object) (object, error) {
	token, _ := r.token.Load().(string)
	if token == "" {
		return nil, invalid
	}
	if path != knowledgePath {
		id, err := nonce()
		if err != nil {
			return nil, err
		}
		params["call_id"] = id[:32]
		params["version"] = r.config.Version
		g := r.config.Generation
		if g == 0 {
			g = r.builtin.generation
		}
		params["generation"] = g
	}
	data, err := json.Marshal(params)
	if err != nil {
		return nil, invalid
	}
	req, err := http.NewRequestWithContext(ctx, "POST", strings.TrimRight(r.config.Endpoint, "/")+path, bytes.NewReader(data))
	if err != nil {
		return nil, invalid
	}
	cl := New(r.config, token, r.secret)
	cl.http.Transport = r.platformTransport
	req.Header = cl.GatewayHeaders()
	injectParent(req)
	attempt, _ := ctx.Value(discoveryAttempt{}).(*telemetry.Discovery)
	attempt.Inject(req)
	req.Header.Set("Content-Type", "application/json")
	// A tool may mutate external state. Send it once, without following redirects.
	resp, err := cl.http.Do(req)
	if err != nil {
		var timeout net.Error
		attempt.Transport(errors.As(err, &timeout) && timeout.Timeout())
		if path == discoveryPath && ctx.Err() == nil {
			return nil, discoveryUnavailable
		}
		return nil, invalid
	}
	defer resp.Body.Close()
	attempt.Response(resp.StatusCode, resp.Header, "", false)
	raw, err := io.ReadAll(io.LimitReader(resp.Body, (8<<20)+1))
	if err != nil || len(raw) > 8<<20 {
		return nil, invalid
	}
	v, parseErr := parsePayload(raw)
	envelope, _ := v.(object)
	if attempt != nil {
		nested, _ := envelope["error"].(object)
		code := envelope["code"]
		rejected := resp.StatusCode/100 != 2 || envelope["result"] == false || code != nil && code != "success" && code != "0" && code != json.Number("0")
		if nested["code"] != nil {
			code = nested["code"]
		}
		text, _ := code.(string)
		if n, ok := code.(json.Number); ok {
			text = n.String()
		}
		attempt.Response(resp.StatusCode, resp.Header, text, rejected)
	}
	if resp.StatusCode/100 != 2 {
		if path == discoveryPath && ctx.Err() == nil && discoveryOutage(resp.StatusCode, raw) {
			return nil, discoveryUnavailable
		}
		return nil, invalid
	}
	if parseErr != nil {
		return nil, invalid
	}
	if envelope["result"] == false {
		return nil, invalid
	}
	if code, ok := envelope["code"]; ok && code != "success" && code != "0" && code != json.Number("0") {
		return nil, invalid
	}
	result, ok := envelope["data"].(object)
	if !ok {
		return nil, invalid
	}
	return result, nil
}

type toolSession struct {
	refs       *referenceScope
	route      *modelRoute
	mu         sync.Mutex
	catalog    map[string]object
	order      []string
	registered atomic.Value
	expires    time.Time
}

var safeAlias = regexp.MustCompile("^[a-zA-Z0-9_-]{1,64}$")

func alias(name string) string {
	switch name {
	case "knowledge_retrieval", "tool_search", "tool_describe", "tool_call":
	default:
		if safeAlias.MatchString(name) && !strings.HasPrefix(name, "aidev_alias_") {
			return name
		}
	}
	return "aidev_alias_" + fmt.Sprintf("%x", sha256.Sum256([]byte(name)))[:16]
}
func (s *toolSession) refresh(ctx context.Context) error {
	s.catalog = nil
	var items []any
	if s.route.builtin.tools {
		data, err := s.route.postTool(ctx, discoveryPath, object{"action": "list"})
		if err != nil {
			return err
		}
		var ok bool
		items, ok = data["tools"].([]any)
		if !ok {
			return invalid
		}
	}
	catalog := map[string]object{}
	order := []string{}
	for _, item := range items {
		t, _ := item.(object)
		name, _ := t["name"].(string)
		rev, _ := t["revision"].(string)
		_, desc := t["description"].(string)
		_, schema := t["inputSchema"].(object)
		key := alias(name)
		if name == "" || rev == "" || !desc || !schema || catalog[key] != nil {
			return invalid
		}
		if t["credential_type"] == "blueapps" {
			target, _ := t["target"].(object)
			if !present(target["url"]) || !present(target["method"]) {
				return invalid
			}
		}
		order = append(order, key)
		catalog[key] = t
	}
	s.order = order
	s.catalog = catalog
	s.expires = time.Now().Add(time.Minute)
	return nil
}
func projectTool(name string, t object) object {
	return object{"name": name, "description": t["description"], "inputSchema": t["inputSchema"]}
}
func descriptor(name, description string, keys ...string) object {
	props := object{}
	for _, key := range keys {
		kind := "string"
		if key == "arguments" {
			kind = "object"
		}
		props[key] = object{"type": kind}
	}
	return object{"name": name, "description": description, "inputSchema": object{"type": "object", "properties": props, "required": keys, "additionalProperties": false}}
}
func (s *toolSession) discover(ctx context.Context) (result []object, failure error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	// Complete diagnostics in catalog refresh order, including recovery.
	if attempt, _ := ctx.Value(discoveryAttempt{}).(*telemetry.Discovery); attempt != nil {
		defer func() { attempt.Finish(failure == nil) }()
	}
	if err := s.refresh(ctx); err != nil {
		if err == discoveryUnavailable && len(s.route.builtin.options) > 0 && ctx.Err() == nil {
			s.registered.Store(map[string]string{})
			return []object{s.knowledgeDescriptor()}, nil
		}
		return nil, err
	}
	registered := map[string]string{}
	list := []object{}
	for _, name := range s.order {
		t := s.catalog[name]
		registered[name] = t["revision"].(string)
		list = append(list, projectTool(name, t))
	}
	if len(list) > 20 {
		list = []object{
			descriptor("tool_search", "按名称或描述搜索可用工具，空字符串列出目录", "query"),
			descriptor("tool_describe", "查看指定工具的输入参数定义", "tool_name"),
			descriptor("tool_call", "按工具名和已查询的参数定义调用工具", "tool_name", "arguments"),
		}
	}
	if b := s.route.builtin; len(b.options) > 0 {
		list = append(list, s.knowledgeDescriptor())
	}
	s.registered.Store(registered)
	return list, nil
}
func (s *toolSession) call(ctx context.Context, name string, args object) (any, error) {
	if name == "knowledge_retrieval" && len(s.route.builtin.options) > 0 {
		if binding, ok := ctx.Value(gatewayRequest{}).(gatewayBinding); ok {
			if binding.refs == nil {
				return nil, invalid
			}
			return binding.refs.retrieve(ctx, s.route, args)
		}
		if s.refs != nil {
			return s.refs.retrieve(ctx, s.route, args)
		}
		return s.route.query(ctx, args)
	}
	// Capture the revisions visible at entry, before waiting for an in-flight list.
	registered, _ := s.registered.Load().(map[string]string)
	if registered == nil {
		return nil, invalid
	}
	s.mu.Lock()
	if s.catalog == nil || !time.Now().Before(s.expires) {
		if err := s.refresh(ctx); err != nil {
			s.mu.Unlock()
			return nil, err
		}
	}
	// Refresh replaces each immutable catalog. Do not hold the discovery lock during invocation.
	catalog, order := s.catalog, s.order
	s.mu.Unlock()
	if len(registered) > 20 {
		key, _ := args["tool_name"].(string)
		switch name {
		case "tool_search":
			q, ok := args["query"].(string)
			if !ok || len(args) != 1 {
				return nil, invalid
			}
			result := []object{}
			for _, k := range order {
				t := catalog[k]
				if registered[k] == t["revision"] && strings.Contains(strings.ToLower(k+" "+t["description"].(string)), strings.ToLower(q)) {
					result = append(result, object{"name": k, "description": t["description"]})
				}
			}
			return result, nil
		case "tool_describe":
			if len(args) != 1 || registered[key] != catalog[key]["revision"] {
				return nil, invalid
			}
			return projectTool(key, catalog[key]), nil
		case "tool_call":
			inner, ok := args["arguments"].(object)
			if !ok || len(args) != 2 {
				return nil, invalid
			}
			name, args = key, inner
		default:
			return nil, invalid
		}
	}
	t := catalog[name]
	if t == nil || registered[name] != t["revision"] {
		return nil, invalid
	}
	schema := t["inputSchema"].(object)
	props, ok := schema["properties"].(object)
	if !ok {
		return nil, invalid
	}
	for k := range args {
		if _, ok := props[k]; !ok {
			return nil, invalid
		}
	}
	if required, exists := schema["required"]; exists {
		keys, ok := required.([]any)
		if !ok {
			return nil, invalid
		}
		for _, raw := range keys {
			k, ok := raw.(string)
			if !ok {
				return nil, invalid
			}
			if _, ok = args[k]; !ok {
				return nil, invalid
			}
		}
	}
	switch t["credential_type"] {
	case "custom", "null":
		data, err := s.route.postTool(ctx, invokePath, object{"action": "invoke", "arguments": args, "code": t["name"], "revision": t["revision"]})
		result, ok := data["result"]
		if err != nil || !ok {
			return nil, invalid
		}
		return result, nil
	case "blueapps":
		return s.route.direct(ctx, t["target"].(object), props, args)
	}
	return nil, invalid
}
