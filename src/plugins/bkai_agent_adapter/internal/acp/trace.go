package acp

import (
	"crypto/rand"
	"encoding/hex"
	"regexp"
	"strings"
	"sync"
	"time"

	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/telemetry"
)

var traceParent = regexp.MustCompile("^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
var traceName = regexp.MustCompile("^[A-Za-z0-9_.:-]{1,128}$")

// A turn has a single writer. Publish completed records only after the
// journal terminal event; replaying a claim must not create another trace.
func (t *TurnTrace) EnableCapture(allow bool) {
	if t != nil {
		t.capture = allow
	}
}

type TurnTrace struct {
	proxy                       *platform.ModelProxy
	capture                     bool
	output                      telemetry.TextBuffer
	queued                      int64
	state                       string
	mu                          sync.Mutex
	models                      []object
	trace, parent, root, invoke string
	started                     int64
	success                     bool
	tools                       []object
	pending                     map[string]object
}

func (t *TurnTrace) ID() string {
	if t == nil {
		return ""
	}
	return t.trace
}
func (t *TurnTrace) captureOutput(events []protocol.Event) {
	if t == nil || !t.capture {
		return
	}
	for _, event := range events {
		if event["type"] == "TEXT_MESSAGE_CONTENT" {
			delta, _ := event["delta"].(string)
			t.output.Add(delta)
		}
	}
}
func (t *TurnTrace) observeTools(engine string, direct bool, events []protocol.Event) {
	if t == nil {
		return
	}
	source := engine + ".acp"
	if direct {
		source = "openclaw.gateway"
	}
	for _, e := range events {
		switch e["type"] {
		case "TOOL_CALL_START":
			id, _ := e["toolCallId"].(string)
			name := ""
			for _, next := range events {
				if next["name"] != "acp.tool_status" {
					continue
				}
				v, _ := next["value"].(object)
				if v["toolCallId"] != id {
					continue
				}
				update, _ := v["update"].(object)
				meta, _ := update["_meta"].(object)
				name, _ = meta["toolName"].(string)
				break
			}
			t.startTool(id, name, engine, source, t.proxy)
		case "CUSTOM":
			if e["name"] != "acp.tool_status" {
				continue
			}
			value, _ := e["value"].(object)
			id, _ := value["toolCallId"].(string)
			update, _ := value["update"].(object)
			status, _ := update["status"].(string)
			terminal := status == "completed" || status == "failed"
			t.toolContent(id, update["rawInput"], nil)
			if terminal {
				meta, _ := update["_meta"].(object)
				if meta["partial"] != true {
					t.toolContent(id, nil, update["rawOutput"])
				}
				t.endTool(id, status == "completed")
			}
		}
	}
}
func (t *TurnTrace) carrier() string {
	if t == nil {
		return ""
	}
	return "00-" + t.trace + "-" + t.invoke + "-01"
}
func randomID(size int) string {
	var buf [16]byte
	if _, e := rand.Read(buf[:size]); e != nil {
		return ""
	}
	return hex.EncodeToString(buf[:size])
}
func NewTurnTrace(parent string) *TurnTrace {
	t := &TurnTrace{started: time.Now().UnixNano(), root: randomID(8), invoke: randomID(8), pending: map[string]object{}}
	if parent == "" {
		t.trace = randomID(16)
	} else {
		parts := traceParent.FindStringSubmatch(parent)
		if parts == nil || strings.Trim(parts[1], "0") == "" || strings.Trim(parts[2], "0") == "" {
			return NewTurnTrace("")
		}
		if !strings.Contains("13579bdf", parts[3][1:]) {
			return nil
		}
		t.trace, t.parent = parts[1], parts[2]
	}
	if t.trace == "" || t.root == "" || t.invoke == "" {
		return nil
	}
	return t
}
func (t *TurnTrace) record(name, kind, id, parent string, attrs object, start int64) object {
	return object{"name": name, "kind": kind, "trace_id": t.trace, "span_id": id, "parent_span_id": parent, "start_ns": start, "status_message": "", "attributes": attrs}
}
func finishSpan(span object, success bool, end int64) {
	span["end_ns"] = end
	span["status"] = "ERROR"
	if success {
		span["status"] = "OK"
	}
}
func (t *TurnTrace) beginTool(id, name string, p *platform.ModelProxy) {
	t.startTool(id, name, "pi", "pi.rpc", p)
}
func (t *TurnTrace) startTool(id, name, engine, source string, p *platform.ModelProxy) {
	if t == nil || len(t.tools) >= 254 {
		return
	}
	sid := randomID(8)
	if sid == "" {
		return
	}
	attrs := object{"aidev.engine_code": engine, "aidev.telemetry.source": source, "gen_ai.operation.name": "execute_tool", "gen_ai.tool.type": "function", "tool.call_index": len(t.tools) + 1}
	if validToolName(name) {
		attrs["gen_ai.tool.name"] = name
		attrs["tool.name"] = name
		if p != nil {
			if meta, ok := p.ToolOrigin(engine, name); ok {
				attrs["tool.type"] = "mcp"
				attrs["mcp.method.name"] = "tools/call"
				attrs["mcp.server.name"] = meta.Server
				attrs["mcp.transport"] = meta.Transport
			}
		}
	}
	if traceName.MatchString(id) {
		attrs["gen_ai.tool.call.id"] = id
	}
	span := t.record("tool.execution", "INTERNAL", sid, t.invoke, attrs, time.Now().UnixNano())
	t.tools = append(t.tools, span)
	t.pending[id] = span
}

// Only protocol payloads can contribute content. A title or a partial
// progress report is never a substitute for an argument or final result.
func (t *TurnTrace) toolContent(id string, input, output any) {
	if t == nil || !t.capture || t.pending[id] == nil {
		return
	}
	attrs := t.pending[id]["attributes"].(object)
	if input != nil && attrs["tool.input"] == nil {
		encoded := telemetry.ToolPayload(input, 49152)
		attrs["gen_ai.tool.call.arguments"] = encoded
		attrs["tool.input"] = encoded
	}
	if output != nil {
		attrs["gen_ai.tool.call.result"] = telemetry.ToolPayload(output, 20480)
	}
}
func (t *TurnTrace) endTool(id string, success bool) {
	if t == nil {
		return
	}
	if span := t.pending[id]; span != nil {
		finishSpan(span, success, time.Now().UnixNano())
		delete(t.pending, id)
	}
}
func (t *TurnTrace) addModels(batch []object) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if len(t.models)+len(batch) <= 254 {
		t.models = append(t.models, batch...)
	}
}
func (t Turn) Spans() []object {
	tr := t.Trace
	if tr == nil {
		return nil
	}
	end := time.Now().UnixNano()
	for _, span := range tr.pending {
		finishSpan(span, false, end)
	}
	identity := func() object {
		attrs := telemetry.RuntimeAttributes()
		attrs["aidev.engine_code"] = t.Config.Engine
		attrs["aidev.run.id"] = t.Run
		attrs["aidev.session.code"] = t.Thread
		attrs["gen_ai.conversation.id"] = t.Thread
		if t.Config.Agent != "" {
			attrs["agent.info.code"] = t.Config.Agent
		}
		return attrs
	}
	root := tr.record("agent.execution", "SERVER", tr.root, tr.parent, identity(), tr.started)
	subject := t.Snapshot.AgentIdentity()
	info := root["attributes"].(object)
	info["agent.session.start_time_unix_nano"] = tr.started
	info["agent.session.caller_bk_app_code"] = t.Config.App
	info["agent.session.session_code"] = t.Thread
	info["agent.info.type"] = subject.Type
	info["agent.info.service_catalogue"] = subject.Catalogue
	info["agent.info.updated_by"] = subject.UpdatedBy
	attrs := identity()
	if tr.capture {
		if text := telemetry.Message(attrs, "user", t.Text); text != "" {
			info["agent.session.input"] = text
		}
		tr.output.Output(attrs)
	}
	if subject.ID != "" {
		attrs["gen_ai.agent.id"] = subject.ID
		info["agent.info.id"] = subject.ID
	}
	if subject.Name != "" {
		attrs["gen_ai.agent.name"] = subject.Name
		info["agent.info.name"] = subject.Name
	}
	if username, ok := attrs["aidev.username"].(string); ok && strings.TrimSpace(username) != "" {
		attrs["user.id"] = username
		attrs["user.name"] = username
		info["agent.session.executor"] = username
	}
	attrs["gen_ai.operation.name"] = "invoke_agent"
	name := "invoke_agent"
	if traceName.MatchString(t.Config.Agent) {
		name += " " + t.Config.Agent
		attrs["aidev.agent.code"] = t.Config.Agent
	}
	invoke := tr.record(name, "INTERNAL", tr.invoke, tr.root, attrs, tr.started)
	finishSpan(root, tr.success, end)
	finishSpan(invoke, tr.success, end)
	rows := []object{root, invoke}
	if tr.queued > 0 {
		queue := tr.record("turn.queue", "INTERNAL", randomID(8), tr.parent, identity(), tr.queued)
		queue["status"] = "UNSET"
		queue["end_ns"] = tr.started
		rows = append(rows, queue)
	}
	rows = append(rows, tr.tools...)
	if len(rows) > 256 {
		rows = rows[:256]
	}
	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(rows)+len(tr.models) <= 256 {
		for _, model := range tr.models {
			if model["name"] != "chat_model.generate" {
				continue
			}
			attrs, _ := model["attributes"].(object)
			ids, _ := attrs["gen_ai.response.tool_call_ids"].([]string)
			for _, id := range ids {
				for _, tool := range tr.tools {
					a := tool["attributes"].(object)
					if a["gen_ai.tool.call.id"] == id {
						a["aidev.model.span_id"] = model["span_id"]
					}
				}
			}
		}
		rows = append(rows, tr.models...)
	}
	if tr.state != "" {
		for _, row := range rows {
			row["tracestate"] = tr.state
		}
	}
	return rows
}

// Queue metadata must never reject a valid chat or change the sampling decision.
func (t *TurnTrace) Queue(start int64, state string) {
	if t == nil {
		return
	}
	if start <= 0 || start > t.started {
		start = 0
	}
	t.queued = start
	if t.parent != "" && len(state) <= 512 && strings.IndexFunc(state, func(r rune) bool { return r < 32 || r > 126 }) < 0 {
		t.state = state
	}
}

func validToolName(name string) bool {
	if len(name) > 128 {
		return false
	}
	for _, part := range strings.Split(name, "/") {
		if part == "." || part == ".." || !traceName.MatchString(part) {
			return false
		}
	}
	return true
}
