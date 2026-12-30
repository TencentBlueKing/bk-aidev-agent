package platform

import (
	"encoding/json"
	"net/url"
	"sort"
	"strings"

	"aidev/adapter/internal/telemetry"
)

func imageLocation(raw string) string {
	// Do not export local paths, embedded image bytes, userinfo, query
	// credentials or fragments even to a content-enabled collector.
	if len(raw) > 4096 {
		return "[redacted]"
	}
	u, err := url.Parse(raw)
	if err != nil || u.Hostname() == "" || u.User != nil || (u.Scheme != "http" && u.Scheme != "https") {
		return "[redacted]"
	}
	u.RawQuery, u.Fragment, u.RawFragment, u.ForceQuery = "", "", "", false
	return u.String()
}

func modelCall(id, name string, args any) object {
	part := object{"type": "tool_call", "id": id, "name": name}
	if raw, ok := args.(string); ok {
		if parsed, err := parsePayload([]byte(raw)); err == nil {
			args = parsed
		} else {
			args = "[redacted]"
		}
	}
	if args != nil {
		part["arguments"] = args
	}
	return part
}
func modelMessage(msg object) object {
	role, _ := msg["role"].(string)
	switch role {
	case "developer":
		role = "system"
	case "function":
		role = "tool"
	case "assistant", "system", "tool", "user":
	default:
		role = "user"
	}
	parts := []any{}
	add := func(kind string, value any) {
		if text, ok := value.(string); ok && text != "" {
			parts = append(parts, object{"type": kind, "content": text})
		}
	}
	if role == "tool" {
		id, _ := msg["tool_call_id"].(string)
		parts = append(parts, object{"type": "tool_call_response", "id": id, "response": telemetry.ToolPayload(msg["content"], 81920)})
	} else {
		if text, _ := msg["reasoning_content"].(string); text != "" {
			add("reasoning", text)
		} else {
			add("reasoning", msg["reasoning"])
		}
		add("text", msg["content"])
		blocks, _ := msg["content"].([]any)
		for _, item := range blocks {
			if len(parts) >= 512 {
				break
			}
			add("text", item)
			block, _ := item.(object)
			switch block["type"] {
			case "text":
				add("text", block["text"])
			case "image_url":
				image, _ := block["image_url"].(object)
				if raw, _ := image["url"].(string); raw != "" {
					parts = append(parts, object{"type": "uri", "modality": "image", "uri": imageLocation(raw)})
				}
			case "reasoning":
				if text, _ := block["reasoning"].(string); text != "" {
					add("reasoning", text)
				} else {
					add("reasoning", block["text"])
				}
			}
		}
		if role == "assistant" {
			calls, _ := msg["tool_calls"].([]any)
			for _, entry := range calls {
				if len(parts) >= 512 {
					break
				}
				tc, ok := entry.(object)
				if !ok {
					continue
				}
				fn, _ := tc["function"].(object)
				id, _ := tc["id"].(string)
				name, _ := fn["name"].(string)
				if name == "" {
					name, _ = tc["name"].(string)
				}
				parts = append(parts, modelCall(id, name, fn["arguments"]))
			}
		}
	}
	return object{"role": role, "parts": parts}
}

func (o *modelObservation) captureInput(body object) {
	o.output = &modelOutput{choices: map[int]*modelChoice{}}
	attrs := o.root["attributes"].(object)
	if messages, ok := body["messages"].([]any); ok {
		original := len(messages)
		if original > 512 {
			messages = messages[original-512:]
		}
		entries := make([]any, 0, len(messages))
		for _, entry := range messages {
			if msg, ok := entry.(object); ok {
				entries = append(entries, modelMessage(msg))
			}
		}
		telemetry.Structured(attrs, "gen_ai.input.messages", entries, 81920)
		if original > 512 {
			attrs["llm.input_truncated"] = true
		}
	}
	var definitions []any
	for _, field := range []string{"tools", "functions"} {
		list, _ := body[field].([]any)
		for _, entry := range list {
			if len(definitions) >= 256 {
				break
			}
			item, ok := entry.(object)
			if !ok {
				continue
			}
			if fn, ok := item["function"].(object); ok {
				item = fn
			}
			definitions = append(definitions, object{"type": "function", "name": item["name"], "description": item["description"], "parameters": item["parameters"]})
		}
	}
	if len(definitions) > 0 {
		telemetry.Structured(attrs, "gen_ai.tool.definitions", definitions, 24576)
	}
}

type modelOutput struct {
	choices map[int]*modelChoice
	bytes   int
	dropped bool
}
type modelChoice struct {
	text, reasoning strings.Builder
	tools           map[int]*modelTool
}
type modelTool struct {
	id         string
	name, args strings.Builder
}

func indexOf(value any, fallback int) int {
	if n, ok := value.(json.Number); ok {
		if i, e := n.Int64(); e == nil && i >= 0 && i < 1<<30 {
			return int(i)
		}
	}
	return fallback
}
func (o *modelOutput) collect(raw []byte, sse bool) {
	if o == nil || o.dropped {
		return
	}
	parsed, e := parsePayload(raw)
	if e != nil {
		o.dropped = true
		return
	}
	event, _ := parsed.(object)
	list, _ := event["choices"].([]any)
	for i, entry := range list {
		row, ok := entry.(object)
		if !ok {
			continue
		}
		idx := indexOf(row["index"], i)
		msg, _ := row["message"].(object)
		if delta, ok := row["delta"].(object); ok && (sse || msg == nil) {
			msg = delta
		}
		if msg == nil {
			continue
		}
		c := o.choices[idx]
		if c == nil {
			if len(o.choices) >= 16 {
				continue
			}
			c = &modelChoice{tools: map[int]*modelTool{}}
			o.choices[idx] = c
		}
		appendText := func(dst *strings.Builder, v any) {
			text, _ := v.(string)
			o.bytes += len(text)
			if o.bytes > 4*20480 {
				o.dropped = true
				return
			}
			dst.WriteString(text)
		}
		appendText(&c.text, msg["content"])
		if text, _ := msg["reasoning_content"].(string); text != "" {
			appendText(&c.reasoning, text)
		} else {
			appendText(&c.reasoning, msg["reasoning"])
		}
		calls, _ := msg["tool_calls"].([]any)
		for j, v := range calls {
			call, ok := v.(object)
			if !ok {
				continue
			}
			index := indexOf(call["index"], j)
			tool := c.tools[index]
			if tool == nil {
				if len(c.tools) >= 64 {
					continue
				}
				tool = &modelTool{}
				c.tools[index] = tool
			}
			if id, _ := call["id"].(string); id != "" && len(id) <= 256 {
				tool.id = id
			}
			fn, _ := call["function"].(object)
			appendText(&tool.name, fn["name"])
			if arg, ok := fn["arguments"].(string); ok {
				appendText(&tool.args, arg)
			} else if fn["arguments"] != nil {
				b, _ := json.Marshal(fn["arguments"])
				appendText(&tool.args, string(b))
			}
		}
	}
}
func sortedIndexes[T any](m map[int]T) []int {
	keys := make([]int, 0, len(m))
	for i := range m {
		keys = append(keys, i)
	}
	sort.Ints(keys)
	return keys
}
func (o *modelOutput) Output(attrs object) {
	if o.dropped {
		attrs["llm.output_truncated"] = true
		return
	}
	var entries []any
	for _, idx := range sortedIndexes(o.choices) {
		c := o.choices[idx]
		parts := []any{}
		if c.reasoning.Len() > 0 {
			parts = append(parts, object{"type": "reasoning", "content": c.reasoning.String()})
		}
		if c.text.Len() > 0 {
			parts = append(parts, object{"type": "text", "content": c.text.String()})
		}
		for _, i := range sortedIndexes(c.tools) {
			tool := c.tools[i]
			var args any
			if tool.args.Len() > 0 {
				args = tool.args.String()
			}
			parts = append(parts, modelCall(tool.id, tool.name.String(), args))
		}
		entries = append(entries, object{"role": "assistant", "parts": parts})
	}
	if len(entries) > 0 {
		telemetry.Structured(attrs, "gen_ai.output.messages", entries, 20480)
	}
}
