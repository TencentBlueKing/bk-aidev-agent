// Package protocol maps decoded ACP session updates to ordered AG-UI batches.
package protocol

import (
	"encoding/json"
	"errors"
	"fmt"
	"sort"
)

type Event map[string]any
type object = map[string]any

type tool struct {
	id                         string
	input, output              any
	hasOutput, args, end, done bool
}

func (t *tool) observe(u object) {
	if v, ok := u["rawInput"]; ok {
		t.input = v
	}
	v, ok := u["rawOutput"]
	if !ok {
		v, ok = u["content"]
	}
	if ok {
		t.output = v
		t.hasOutput = true
	}
}

func (t *tool) close(status string, recovery bool) ([]Event, error) {
	if t.done {
		return nil, nil
	}
	var events []Event
	if !t.args {
		b, err := json.Marshal(t.input)
		if err != nil {
			return nil, err
		}
		events = append(events, Event{"type": "TOOL_CALL_ARGS", "toolCallId": t.id, "delta": string(b)})
	}
	if !t.end {
		events = append(events, Event{"type": "TOOL_CALL_END", "toolCallId": t.id})
	}
	result := object{"status": status}
	if t.hasOutput {
		result["output"] = t.output
	} else if !recovery {
		result["output"] = []any{}
	}
	b, err := json.Marshal(result)
	if err != nil {
		return nil, err
	}
	t.done = true
	return append(events, Event{"type": "TOOL_CALL_RESULT", "toolCallId": t.id, "messageId": t.id + ":result", "role": "tool", "content": string(b)}), nil
}

// Mapper belongs to one run. The caller serializes updates and persists each
// returned batch atomically. On persistence failure recover from committed events.
type Mapper struct {
	run, thread string
	source      *string
	message     string
	number      int
	tools       map[string]*tool
	order       []*tool
	done        bool
}

func NewMapper(run, thread string) *Mapper {
	return &Mapper{run: run, thread: thread, tools: map[string]*tool{}}
}
func endMessage(id string) Event { return Event{"type": "TEXT_MESSAGE_END", "messageId": id} }
func (m *Mapper) closeMessage() []Event {
	if m.message == "" {
		return nil
	}
	e := endMessage(m.message)
	m.message = ""
	return []Event{e}
}

func (m *Mapper) Update(u object) ([]Event, error) {
	if m.done {
		return nil, nil
	}
	kind, _ := u["sessionUpdate"].(string)
	c, _ := u["content"].(object)
	if kind == "agent_message_chunk" && c["type"] == "text" {
		delta, _ := c["text"].(string)
		if delta == "" {
			return nil, nil
		}
		source, present := u["messageId"].(string)
		var out []Event
		if m.message == "" || present != (m.source != nil) || (present && source != *m.source) {
			out = m.closeMessage()
			m.number++
			m.message = fmt.Sprintf("%s:message:%d", m.run, m.number)
			m.source = nil
			if present {
				m.source = &source
			}
			out = append(out, Event{"type": "TEXT_MESSAGE_START", "messageId": m.message, "role": "assistant"})
		}
		return append(out, Event{"type": "TEXT_MESSAGE_CONTENT", "messageId": m.message, "delta": delta}), nil
	}
	if kind != "tool_call" && kind != "tool_call_update" {
		return []Event{{"type": "CUSTOM", "name": "acp.session_update", "value": u}}, nil
	}
	id, _ := u["toolCallId"].(string)
	if id == "" {
		return nil, errors.New("missing toolCallId")
	}
	t := m.tools[id]
	if t != nil && t.done {
		return nil, nil
	}
	out := m.closeMessage()
	if t == nil {
		t = &tool{id: fmt.Sprintf("%s:tool:%d", m.run, len(m.order)+1), input: object{}}
		m.order = append(m.order, t)
		m.tools[id] = t
		title, _ := u["title"].(string)
		if title == "" {
			title = "tool"
		}
		out = append(out, Event{"type": "TOOL_CALL_START", "toolCallId": t.id, "toolCallName": title})
	}
	t.observe(u)
	out = append(out, Event{"type": "CUSTOM", "name": "acp.tool_status", "value": object{"toolCallId": t.id, "update": u}})
	if status, _ := u["status"].(string); status == "completed" || status == "failed" {
		tail, err := t.close(status, false)
		if err != nil {
			return nil, err
		}
		out = append(out, tail...)
	}
	return out, nil
}

func (m *Mapper) Finish(reason *string, code string) ([]Event, error) {
	if m.done {
		return nil, nil
	}
	out := m.closeMessage()
	for _, t := range m.order {
		tail, err := t.close("unknown", false)
		if err != nil {
			return nil, err
		}
		out = append(out, tail...)
	}
	m.done = true
	if code != "" {
		return append(out, Event{"type": "RUN_ERROR", "code": code, "message": "ACP execution interrupted; outcome unknown"}), nil
	}
	return append(out, Event{"type": "RUN_FINISHED", "threadId": m.thread, "runId": m.run, "result": object{"stopReason": reason}}), nil
}

// Abort reconstructs open lifecycles from durable events after interruption.
func Abort(events []Event, run, thread, code, message string) ([]Event, error) {
	started := false
	messages := map[string]bool{}
	tools := map[string]*tool{}
	var order []*tool
	for _, e := range events {
		mid, _ := e["messageId"].(string)
		id, _ := e["toolCallId"].(string)
		switch e["type"] {
		case "RUN_STARTED":
			started = true
		case "RUN_ERROR", "RUN_FINISHED":
			return nil, nil
		case "TEXT_MESSAGE_START":
			messages[mid] = true
		case "TEXT_MESSAGE_END":
			delete(messages, mid)
		case "TOOL_CALL_START":
			t := &tool{id: id, input: object{}}
			tools[id] = t
			order = append(order, t)
		case "TOOL_CALL_ARGS":
			if t := tools[id]; t != nil {
				t.args = true
			}
		case "TOOL_CALL_END":
			if t := tools[id]; t != nil {
				t.end = true
			}
		case "TOOL_CALL_RESULT":
			if t := tools[id]; t != nil {
				t.done = true
			}
		case "CUSTOM":
			if e["name"] == "acp.tool_status" {
				v, _ := e["value"].(object)
				key, _ := v["toolCallId"].(string)
				if t := tools[key]; t != nil {
					u, _ := v["update"].(object)
					t.observe(u)
				}
			}
		}
	}
	var out []Event
	if !started {
		out = append(out, Event{"type": "RUN_STARTED", "threadId": thread, "runId": run})
	}
	var ids []string
	for id := range messages {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		out = append(out, endMessage(id))
	}
	for _, t := range order {
		tail, err := t.close("unknown", true)
		if err != nil {
			return nil, err
		}
		out = append(out, tail...)
	}
	return append(out, Event{"type": "RUN_ERROR", "message": message, "code": code}), nil
}
