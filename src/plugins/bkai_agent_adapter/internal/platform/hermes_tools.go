package platform

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"strings"
	"sync"
	"time"
)

// Lightweight Hermes has no MCP client. Expose the same authorized catalog
// at its OpenAI boundary. Keep engine-owned tool calls on the original stream.
type hermesTools struct {
	update  func(object) error
	session *toolSession
	names   map[string]bool
	owner   string
	seen    map[string]bool
}

// An explicit ACP allowlist still governs the original aidev_tools toolset.
func hermesBuiltinEnabled(native object) bool {
	raw, exists := native["platform_toolsets"]
	if !exists {
		return true
	}
	platforms, ok := raw.(object)
	if !ok {
		return false
	}
	selected, exists := platforms["acp"]
	if !exists {
		return true
	}
	switch v := selected.(type) {
	case []any:
		for _, name := range v {
			if name == "aidev_tools" {
				return true
			}
		}
	case []string:
		for _, name := range v {
			if name == "aidev_tools" {
				return true
			}
		}
	}
	return false
}

func (p *ModelProxy) hermesTools(ctx context.Context, body object, owner string) (*hermesTools, error) {
	if p.hermes == nil || p.builtin == nil || body["tool_choice"] == "none" || !hermesBuiltinEnabled(p.route.config.Native) {
		return nil, nil
	}
	if _, ok := body["messages"].([]any); !ok {
		return nil, nil
	}
	tools, _ := body["tools"].([]any)
	reserved := map[string]bool{}
	for _, raw := range tools {
		t, _ := raw.(object)
		fn, _ := t["function"].(object)
		name, _ := fn["name"].(string)
		reserved[name] = true
	}
	session, list, e := p.hermesCatalog.load(ctx, p)
	if e != nil {
		return nil, e
	}
	h := &hermesTools{session: session, names: map[string]bool{}, owner: owner, seen: map[string]bool{}}
	for _, item := range list {
		name := item["name"].(string)
		if reserved[name] {
			continue
		}
		h.names[name] = true
		tools = append(tools, object{"type": "function", "function": object{"name": name, "description": item["description"], "parameters": item["inputSchema"]}})
	}
	if len(h.names) == 0 {
		return nil, nil
	}
	body["tools"] = tools
	body["parallel_tool_calls"] = false
	return h, nil
}

// Validate the entire response before invoking anything. A partial stream,
// duplicate id or mixed engine/adapter batch cannot trigger partial execution.
func (h *hermesTools) execute(ctx context.Context, p *ModelProxy, body, msg object) (bool, error) {
	calls, _ := msg["tool_calls"].([]any)
	if len(calls) == 0 {
		return false, nil
	}
	type invocation struct {
		id, name, raw string
		args          object
	}
	var batch []invocation
	for _, raw := range calls {
		c, _ := raw.(object)
		fn, _ := c["function"].(object)
		name, _ := fn["name"].(string)
		if !h.names[name] {
			continue
		}
		id, _ := c["id"].(string)
		str, _ := fn["arguments"].(string)
		v, e := parsePayload([]byte(str))
		args, ok := v.(object)
		if e != nil || !ok || id == "" || h.seen[id] || len(h.seen) >= 32 || c["type"] != "function" {
			return false, invalid
		}
		h.seen[id] = true
		batch = append(batch, invocation{id, name, str, args})
	}
	if len(batch) == 0 {
		return false, nil
	}
	if len(batch) != len(calls) {
		return false, invalid
	}
	history := append(body["messages"].([]any), msg)
	for _, c := range batch {
		if ctx.Err() != nil || h.owner == "" || p.session.Load() != h.owner {
			return false, invalid
		}
		// The proxy-only tool history is journaled via ACP, not written to Hermes state.db.
		var eventID string
		if h.update != nil {
			id, e := nonce()
			if e != nil {
				return false, e
			}
			eventID = "hermes-proxy-" + id
			// The mapper redacts references in place. Never mutate the actual arguments.
			input, e := parsePayload([]byte(c.raw))
			if e != nil {
				return false, e
			}
			if e = h.update(object{"sessionUpdate": "tool_call", "toolCallId": eventID, "title": c.name, "_meta": object{"toolName": c.name}, "status": "in_progress", "rawInput": input}); e != nil {
				return false, e
			}
		}
		if ctx.Err() != nil || p.session.Load() != h.owner {
			return false, invalid
		}
		result, err := h.session.call(ctx, c.name, c.args)
		text := toolContent(result, err)["content"].([]object)[0]["text"]
		if h.update != nil {
			status := "completed"
			if err != nil {
				status = "failed"
			}
			if e := h.update(object{"sessionUpdate": "tool_call_update", "toolCallId": eventID, "status": status, "rawOutput": text}); e != nil {
				return false, e
			}
		}
		history = append(history, object{"role": "tool", "tool_call_id": c.id, "content": text})
	}
	body["messages"] = history
	body["tool_choice"] = "auto"
	return true, nil
}

const hermesResponseLimit = 8 << 20

// A tool turn can start with role, reasoning or text. Hold that prefix until
// the response is classified, so a follow-up owns its own status and headers.
func hermesResponse(source io.Reader, sse bool) (object, []byte, error) {
	if !sse {
		data, e := io.ReadAll(io.LimitReader(source, hermesResponseLimit+1))
		if e != nil || len(data) > hermesResponseLimit {
			return nil, nil, invalid
		}
		var reply struct {
			Choices []struct {
				Message object
				Finish  string `json:"finish_reason"`
			}
		}
		if json.Unmarshal(data, &reply) == nil && len(reply.Choices) == 1 && reply.Choices[0].Finish == "tool_calls" {
			return reply.Choices[0].Message, data, nil
		}
		return nil, data, nil
	}
	reader := bufio.NewReader(io.LimitReader(source, hermesResponseLimit+1))
	var pending bytes.Buffer
	var calls []any
	var content, reasoning strings.Builder
	finished := false
	for {
		line, e := reader.ReadBytes('\n')
		if e != nil && e != io.EOF {
			return nil, nil, e
		}
		pending.Write(line)
		if pending.Len() > hermesResponseLimit {
			return nil, nil, invalid
		}
		value := bytes.TrimSpace(line)
		if bytes.HasPrefix(value, []byte("data:")) {
			data := bytes.TrimSpace(value[5:])
			if bytes.Equal(data, []byte("[DONE]")) {
				return finishHermesStream(&pending, line, calls, finished, content.String(), reasoning.String())
			}
			var chunk struct {
				Choices []struct {
					Delta  object
					Finish string `json:"finish_reason"`
				}
			}
			if json.Unmarshal(data, &chunk) != nil || len(chunk.Choices) > 1 {
				return nil, nil, invalid
			}
			if len(chunk.Choices) == 1 {
				choice := chunk.Choices[0]
				delta := choice.Delta
				text, _ := delta["content"].(string)
				content.WriteString(text)
				reason, _ := delta["reasoning_content"].(string)
				reasoning.WriteString(reason)
				fragments, _ := delta["tool_calls"].([]any)
				for _, fragment := range fragments {
					part, _ := fragment.(object)
					index, ok := part["index"].(float64)
					if !ok || index < 0 || index > float64(len(calls)) || index != float64(int(index)) || finished {
						return nil, nil, invalid
					}
					if int(index) == len(calls) {
						calls = append(calls, object{"type": "function", "function": object{}})
					}
					call := calls[int(index)].(object)
					if id, ok := part["id"].(string); ok && id != "" {
						if old, exists := call["id"]; exists && old != id {
							return nil, nil, invalid
						}
						call["id"] = id
					}
					fn, _ := part["function"].(object)
					dst := call["function"].(object)
					for _, k := range []string{"name", "arguments"} {
						old, _ := dst[k].(string)
						next, _ := fn[k].(string)
						dst[k] = old + next
					}
				}
				if choice.Finish == "tool_calls" {
					finished = true
				}
			}
		}
		if e == io.EOF {
			return finishHermesStream(&pending, nil, calls, finished, content.String(), reasoning.String())
		}
	}
}

func finishHermesStream(pending *bytes.Buffer, end []byte, calls []any, finished bool, text, reason string) (object, []byte, error) {
	if len(end) > 0 {
		if bytes.HasSuffix(end, []byte("\r\n")) {
			pending.WriteString("\r\n")
		} else {
			pending.WriteByte('\n')
		}
	}
	if len(calls) == 0 {
		return nil, pending.Bytes(), nil
	}
	if !finished {
		return nil, nil, invalid
	}
	msg := object{"role": "assistant", "content": text, "tool_calls": calls}
	if reason != "" {
		msg["reasoning_content"] = reason
	}
	return msg, pending.Bytes(), nil
}

// Share one immutable registration per TTL. Calls already in flight retain
// the revision they saw, even when a new request replaces the catalog.
type hermesCatalog struct {
	mu      sync.Mutex
	session *toolSession
	list    []object
	expires time.Time
}

func (c *hermesCatalog) load(ctx context.Context, p *ModelProxy) (*toolSession, []object, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if err := ctx.Err(); err != nil {
		return nil, nil, err
	}
	if c.session != nil && time.Now().Before(c.expires) {
		return c.session, c.list, nil
	}
	session := &toolSession{route: p.route, refs: p.builtin.refs}
	if p.route.builtin.tools {
		parent, _ := ctx.Value(turnParent{}).(string)
		submit, _ := ctx.Value(discoveryObserver{}).(func([]object))
		ctx = context.WithValue(ctx, discoveryAttempt{}, p.discovery.Begin("hermes", discoveryPath, parent, submit))
	}
	list, e := session.discover(ctx)
	if e != nil {
		return nil, nil, e
	}
	c.session, c.list, c.expires = session, list, session.expires
	return session, list, nil
}
