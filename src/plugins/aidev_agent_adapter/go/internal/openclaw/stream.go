package openclaw

import (
	"encoding/json"
	"regexp"
	"sort"
	"strings"
	"unicode"
)

type stream struct {
	update            func(object) error
	message           object
	sent              map[string]string
	preambles         map[string]string
	tools             map[string]bool
	separate, emitted bool
}

func newStream(update func(object) error) *stream {
	return &stream{update: update, sent: map[string]string{}, preambles: map[string]string{}, tools: map[string]bool{}}
}
func (s *stream) emit(v object) error { s.emitted = true; return s.update(v) }
func (s *stream) chunk(kind, text string) error {
	return s.emit(object{"sessionUpdate": kind, "content": object{"type": "text", "text": text}})
}
func (s *stream) merge(p object) {
	if p["message"] != nil {
		s.message, _ = p["message"].(object)
		return
	}
	delta, ok := p["deltaText"].(string)
	replace := p["replace"] == true
	if !ok || !replace && (delta == "" || s.message == nil) {
		return
	}
	if s.message == nil {
		s.message = object{}
	}
	if text, ok := s.message["content"].(string); ok {
		if !replace {
			delta = text + delta
		}
		s.message["content"] = delta
		return
	}
	blocks, _ := s.message["content"].([]any)
	newBlock := object{"type": "text", "text": delta}
	if replace {
		items := []any{newBlock}
		for _, raw := range blocks {
			b, _ := raw.(object)
			if b["type"] != "text" {
				items = append(items, raw)
			}
		}
		s.message["content"] = items
		return
	}
	for i := len(blocks) - 1; i >= 0; i-- {
		b, _ := blocks[i].(object)
		if b["type"] == "text" {
			prev, _ := b["text"].(string)
			b["text"] = prev + delta
			return
		}
	}
	s.message["content"] = append(blocks, newBlock)
}
func content(msg object, field string) string {
	switch raw := msg["content"].(type) {
	case string:
		if field == "text" {
			return strings.TrimRightFunc(raw, unicode.IsSpace)
		}
	case []any:
		var pieces []string
		for _, item := range raw {
			b, _ := item.(object)
			if b["type"] == field {
				v, _ := b[field].(string)
				pieces = append(pieces, v)
			}
		}
		return strings.TrimRightFunc(strings.Join(pieces, "\n"), unicode.IsSpace)
	}
	return ""
}
func (s *stream) consume(f frame) (string, error) {
	p := f.Payload
	if f.Event == "agent" {
		return "", s.agent(p)
	}
	switch p["state"] {
	case "aborted":
		if msg, _ := p["errorMessage"].(string); msg != "" {
			return "", ErrExecution
		}
		return "cancelled", nil
	case "error", "timeout":
		return "", ErrExecution
	case "delta":
		s.merge(p)
	case "final":
		s.message, _ = p["message"].(object)
	default:
		return "", nil
	}
	for _, field := range []string{"thinking", "text"} {
		full := content(s.message, field)
		prev := s.sent[field]
		if full == prev || !strings.HasPrefix(full, prev) {
			continue
		}
		kind := "agent_message_chunk"
		if field == "thinking" {
			kind = "agent_thought_chunk"
		}
		if err := s.chunk(kind, full[len(prev):]); err != nil {
			return "", err
		}
		s.sent[field] = full
	}
	if p["state"] == "final" {
		if p["stopReason"] == "length" || p["stopReason"] == "max_tokens" {
			return "max_tokens", nil
		}
		return "end_turn", nil
	}
	return "", nil
}

var control = regexp.MustCompile("[\r\t\n]+")

func toolTitle(name string, raw any) string {
	if name == "" {
		name = "tool"
	}
	args, _ := raw.(object)
	if len(args) == 0 {
		return name
	}
	keys := make([]string, 0, len(args))
	for k := range args {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var parts []string
	for _, k := range keys {
		value, ok := args[k].(string)
		if !ok {
			b, _ := json.Marshal(args[k])
			value = string(b)
		}
		if chars := []rune(value); len(chars) > 100 {
			value = string(chars[:100]) + "..."
		}
		parts = append(parts, k+": "+value)
	}
	return control.ReplaceAllString(name+": "+strings.Join(parts, ", "), " ")
}
func toolKind(name string) string {
	name = strings.ToLower(name)
	for _, group := range [][]string{{"read", "read"}, {"edit", "write", "edit"}, {"delete", "delete", "remove"}, {"move", "move", "rename"}, {"search", "search", "find"}, {"execute", "exec", "run", "bash", "shell", "terminal"}, {"fetch", "fetch", "http", "web"}} {
		for _, word := range group[1:] {
			if strings.Contains(name, word) {
				return group[0]
			}
		}
	}
	return "other"
}
func toolContent(raw any) []object {
	var blocks []object
	add := func(v any) {
		if text, ok := v.(string); ok && strings.TrimSpace(text) != "" {
			blocks = append(blocks, object{"type": "content", "content": object{"type": "text", "text": text}})
		}
	}
	add(raw)
	m, _ := raw.(object)
	items, _ := m["content"].([]any)
	for _, item := range items {
		b, _ := item.(object)
		if b["type"] == "text" {
			add(b["text"])
		}
	}
	for _, key := range []string{"text", "message", "error"} {
		if len(blocks) > 0 {
			break
		}
		add(m[key])
	}
	return blocks
}
func (s *stream) agent(p object) error {
	d, _ := p["data"].(object)
	if p["stream"] == "item" && d["kind"] == "preamble" {
		text, _ := d["progressText"].(string)
		text = strings.TrimRightFunc(text, unicode.IsSpace)
		id, _ := d["itemId"].(string)
		prev := s.preambles[id]
		if text == prev || !strings.HasPrefix(text, prev) {
			return nil
		}
		s.preambles[id] = text
		delta := text[len(prev):]
		if prev == "" && s.separate && !strings.HasPrefix(delta, "\n") {
			delta = "\n" + delta
		}
		s.separate = true
		return s.chunk("agent_message_chunk", delta)
	}
	if p["stream"] != "tool" {
		return nil
	}
	id, _ := d["toolCallId"].(string)
	if id == "" {
		return nil
	}
	u := object{"toolCallId": id, "status": "in_progress"}
	switch d["phase"] {
	case "start":
		if s.tools[id] {
			return nil
		}
		s.tools[id] = true
		name, _ := d["name"].(string)
		u["sessionUpdate"] = "tool_call"
		if args, ok := d["args"].(object); ok {
			delete(args, "__aidev_scope")
		}
		u["title"] = toolTitle(name, d["args"])
		u["kind"] = toolKind(name)
		if d["args"] != nil {
			u["rawInput"] = d["args"]
		}
		if name != "" {
			u["_meta"] = object{"toolName": name}
		}
	case "update", "result":
		u["sessionUpdate"] = "tool_call_update"
		out := d["partialResult"]
		if d["phase"] == "result" {
			delete(s.tools, id)
			out = d["result"]
			u["status"] = "completed"
			if d["isError"] == true {
				u["status"] = "failed"
			}
		} else {
			u["_meta"] = object{"partial": true}
		}
		if out != nil {
			u["rawOutput"] = out
		}
		if blocks := toolContent(out); len(blocks) > 0 {
			u["content"] = blocks
		}
	default:
		return nil
	}
	s.separate = false
	return s.emit(u)
}
