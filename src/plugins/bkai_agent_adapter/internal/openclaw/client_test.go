package openclaw

import (
	"context"
	"errors"
	"github.com/gorilla/websocket"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func peer(t *testing.T, handler func(*websocket.Conn)) string {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, err := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer ws.Close()
		ws.SetReadDeadline(time.Now().Add(4 * time.Second))
		handler(ws)
	}))
	t.Cleanup(server.Close)
	return strings.TrimPrefix(server.URL, "http://")
}
func receive(t *testing.T, ws *websocket.Conn, method string) object {
	t.Helper()
	var req object
	if ws.ReadJSON(&req) != nil || req["method"] != method || req["type"] != "req" || req["id"] == nil {
		t.Error("missing request", method)
		return object{"params": object{}}
	}
	return req
}
func respond(ws *websocket.Conn, req object, data object) {
	ws.WriteJSON(object{"type": "res", "id": req["id"], "ok": true, "payload": data})
}
func event(ws *websocket.Conn, kind string, p object) {
	ws.WriteJSON(object{"type": "event", "event": kind, "payload": p})
}
func connected(t *testing.T, handler func(*websocket.Conn)) *Client {
	t.Helper()
	addr := peer(t, func(ws *websocket.Conn) {
		event(ws, "connect.challenge", object{"nonce": "challenge"})
		req := receive(t, ws, "connect")
		p := req["params"].(object)
		auth, _ := p["auth"].(object)
		if auth["token"] != "fixture" || p["minProtocol"] != float64(4) || p["maxProtocol"] != float64(4) {
			t.Error("bad handshake")
		}
		respond(ws, req, object{})
		handler(ws)
	})
	c, err := dial(context.Background(), addr, "fixture")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(c.Close)
	return c
}
func TestHandshakeRejectsMissingChallenge(t *testing.T) {
	addr := peer(t, func(ws *websocket.Conn) { event(ws, "connect.challenge", object{"nonce": " "}) })
	if _, e := dial(context.Background(), addr, "fixture"); e == nil {
		t.Fatal("no nonce")
	}
	if _, e := dial(context.Background(), "example.org:18789", "fixture"); e == nil {
		t.Fatal("nonlocal gateway")
	}
}
func TestResolveLegacySession(t *testing.T) {
	c := connected(t, func(ws *websocket.Conn) {
		for _, key := range []string{"acp-bridge:old", "agent:main:acp-bridge:old"} {
			req := receive(t, ws, "sessions.resolve")
			if req["params"].(object)["key"] != key {
				t.Error("wrong key")
			}
			answer := object{}
			if strings.HasPrefix(key, "agent:") {
				answer["key"] = "resolved"
			}
			respond(ws, req, answer)
		}
	})
	id, e := c.Select(context.Background(), "/work", "old")
	if e != nil || id != "old" || c.key != "resolved" {
		t.Fatal("restore failed")
	}
}
func TestSessionNotRecreated(t *testing.T) {
	c := connected(t, func(ws *websocket.Conn) {
		for i := 0; i < 2; i++ {
			respond(ws, receive(t, ws, "sessions.resolve"), object{})
		}
	})
	if _, e := c.Select(context.Background(), "/work", "gone"); !errors.Is(e, ErrSession) {
		t.Fatal("accepted missing session")
	}
}
func TestSessionCreateOptIn(t *testing.T) {
	t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "false")
	c := connected(t, func(ws *websocket.Conn) {
		req := receive(t, ws, "sessions.create")
		if req["params"].(object)["cwd"] != "/work" {
			t.Error("missing work")
		}
		respond(ws, req, object{"key": "canonical"})
	})
	if id, e := c.Select(context.Background(), "/work", ""); e != nil || len(id) != 36 || c.key != "canonical" {
		t.Fatal("new session")
	}
}
func turn(t *testing.T, h func(*websocket.Conn, object)) *Client {
	t.Helper()
	t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "1")
	c := connected(t, func(ws *websocket.Conn) { h(ws, receive(t, ws, "chat.send")) })
	if _, e := c.Select(context.Background(), "/work", ""); e != nil {
		t.Fatal(e)
	}
	return c
}

var textBlocks = []object{{"type": "text", "text": "hello"}}

func TestStreamBeforeSendAcknowledgement(t *testing.T) {
	c := turn(t, func(ws *websocket.Conn, req object) {
		p := req["params"].(object)
		run := p["idempotencyKey"]
		if p["message"] != "[Working directory: /work]\n\nhello" || run == nil {
			t.Error("bad prompt")
		}
		event(ws, "chat", object{"state": "final", "sessionKey": p["sessionKey"], "runId": "foreign"})
		event(ws, "chat", object{"state": "aborted", "sessionKey": p["sessionKey"]})
		for _, data := range []object{
			{"state": "delta", "deltaText": "ignored"},
			{"state": "delta", "message": object{"content": []object{{"type": "thinking", "thinking": "think"}, {"type": "text", "text": "ab "}}}},
			{"state": "delta", "deltaText": "cd"},
			{"state": "delta", "deltaText": "ab cd", "replace": true},
			{"state": "final", "message": object{"content": "ab cde"}, "stopReason": "length"},
		} {
			data["sessionKey"] = "canonical"
			data["runId"] = run
			event(ws, "chat", data)
		}
	})
	var pieces []string
	reason, e := c.Prompt(context.Background(), nil, textBlocks, func(u object) error { pieces = append(pieces, u["content"].(object)["text"].(string)); return nil })
	if e != nil || reason != "max_tokens" || c.key != "canonical" || strings.Join(pieces, "|") != "think|ab| cd|e" {
		t.Fatal("bad stream merge", pieces, e)
	}
}
func TestAbortMatchesPendingRun(t *testing.T) {
	for _, exact := range []bool{true, false} {
		exact := exact
		ctx, cancel := context.WithCancel(context.Background())
		c := turn(t, func(ws *websocket.Conn, req object) {
			params := req["params"].(object)
			cancel()
			abort := receive(t, ws, "chat.abort")
			p := abort["params"].(object)
			if p["runId"] != params["idempotencyKey"] || p["sessionKey"] != params["sessionKey"] {
				t.Error("abort target")
			}
			id := any("child")
			if exact {
				id = p["runId"]
			}
			respond(ws, abort, object{"aborted": true, "runIds": []any{id}})
			if !exact {
				event(ws, "chat", object{"state": "final", "sessionKey": p["sessionKey"], "runId": p["runId"]})
			}
		})
		result, e := c.Prompt(ctx, nil, textBlocks, nil)
		cancel()
		if e != nil || (result == "cancelled") != exact {
			t.Fatal("unconfirmed abort", result, e)
		}
	}
}
func TestAttachmentRejectionOnlyBeforeOutput(t *testing.T) {
	for _, partial := range []bool{false, true} {
		partial := partial
		c := turn(t, func(ws *websocket.Conn, req object) {
			p := req["params"].(object)
			images, _ := p["attachments"].([]any)
			if len(images) != 1 || images[0].(object)["content"] != "eA==" {
				t.Error("bad attachment")
			}
			if partial {
				event(ws, "chat", object{"sessionKey": p["sessionKey"], "runId": p["idempotencyKey"], "state": "delta", "deltaText": "first", "replace": true})
			}
			ws.WriteJSON(object{"type": "res", "id": req["id"], "ok": false, "error": object{"message": "unsupported attachments private"}})
		})
		blocks := []object{textBlocks[0], {"type": "image", "mimeType": "image/png", "data": "eA=="}}
		_, e := c.Prompt(context.Background(), nil, blocks, func(object) error { return nil })
		if e == nil || errors.Is(e, ErrAttachments) == partial || strings.Contains(e.Error(), "private") {
			t.Fatal("unsafe fallback")
		}
	}
}
func TestAgentToolLifecycleAndPreambles(t *testing.T) {
	var updates []object
	s := newStream(func(u object) error { updates = append(updates, u); return nil })
	for _, p := range []object{
		{"stream": "item", "data": object{"kind": "preamble", "itemId": "i", "progressText": "start"}},
		{"stream": "item", "data": object{"kind": "preamble", "itemId": "i", "progressText": "start here"}},
		{"stream": "item", "data": object{"kind": "preamble", "itemId": "j", "progressText": "next"}},
		{"stream": "tool", "data": object{"toolCallId": "x", "phase": "start", "name": "read_file", "args": object{"path": "a\nb", "__aidev_scope": "internal-marker"}}},
		{"stream": "tool", "data": object{"toolCallId": "x", "phase": "start"}},
		{"stream": "tool", "data": object{"toolCallId": "x", "phase": "update", "partialResult": "half"}},
		{"stream": "tool", "data": object{"toolCallId": "x", "phase": "result", "isError": true, "result": object{"error": "failed"}}},
	} {
		if e := s.agent(p); e != nil {
			t.Fatal(e)
		}
	}
	if len(updates) != 6 || len(updates[3]["rawInput"].(object)) != 1 || updates[1]["content"].(object)["text"] != " here" || updates[2]["content"].(object)["text"] != "\nnext" || updates[3]["kind"] != "read" || updates[3]["title"] != "read_file: path: a b" || updates[5]["status"] != "failed" {
		t.Fatal("incorrect tool sequence")
	}
}

func TestLateAbortAfterNegativeAck(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	c := turn(t, func(ws *websocket.Conn, req object) {
		cancel()
		abort := receive(t, ws, "chat.abort")
		p := abort["params"].(object)
		respond(ws, abort, object{"aborted": false})
		for _, bad := range []any{nil, "child", true} {
			event(ws, "chat", object{"sessionKey": p["sessionKey"], "state": "aborted", "runId": bad, "errorMessage": "foreign"})
		}
		event(ws, "chat", object{"sessionKey": p["sessionKey"], "state": "aborted", "runId": p["runId"]})
	})
	reason, e := c.Prompt(ctx, nil, textBlocks, nil)
	if e != nil || reason != "cancelled" {
		t.Fatal("missing late terminal")
	}
}
func TestApprovalFailsClosed(t *testing.T) {
	c := turn(t, func(ws *websocket.Conn, req object) {
		event(ws, "exec.approval.requested", object{"id": "foreign", "runId": "other"})
		event(ws, "exec.approval.requested", object{})
		event(ws, "exec.approval.requested", object{"id": "pending"})
		event(ws, "agent", object{"stream": "approval", "data": object{"approvalId": "nested"}})
		for _, id := range []string{"pending", "nested"} {
			answer := receive(t, ws, "exec.approval.resolve")
			params := answer["params"].(object)
			if params["id"] != id || params["decision"] != "deny" {
				t.Error("wrong resolution")
			}
			respond(ws, answer, object{})
		}
		respond(ws, req, object{"status": "ok"})
	})
	if reason, e := c.Prompt(context.Background(), nil, textBlocks, nil); e != nil || reason != "end_turn" {
		t.Fatal("approval interrupted chat")
	}
}
func TestAckAndGatewayError(t *testing.T) {
	for _, status := range []string{"ok", "timeout", "error"} {
		status := status
		c := turn(t, func(ws *websocket.Conn, req object) { respond(ws, req, object{"status": status}) })
		reason, e := c.Prompt(context.Background(), nil, textBlocks, nil)
		if status == "ok" && (reason != "end_turn" || e != nil) || status != "ok" && !errors.Is(e, ErrExecution) {
			t.Fatal("wrong acknowledgement")
		}
	}
}

func TestChatSendTraceEnvelope(t *testing.T) {
	parent := "00-" + strings.Repeat("1", 32) + "-" + strings.Repeat("2", 16) + "-01"
	c := turn(t, func(ws *websocket.Conn, req object) {
		params := req["params"].(object)
		if req["traceparent"] != parent || params["traceparent"] != nil {
			t.Error("trace propagation")
		}
		event(ws, "chat", object{"sessionKey": params["sessionKey"], "runId": params["idempotencyKey"], "state": "final", "message": object{"content": "ok"}})
	})
	_, err := c.PromptWithParent(context.Background(), nil, textBlocks, func(object) error { return nil }, parent)
	if err != nil {
		t.Fatal(err)
	}
}
func TestResolveAfterUnrelatedBroadcasts(t *testing.T) {
	c := connected(t, func(ws *websocket.Conn) {
		req := receive(t, ws, "sessions.resolve")
		ws.WriteJSON(object{"type": "event", "payload": []any{1}})
		ws.WriteJSON(object{"type": "event", "id": 4})
		ws.WriteJSON(object{"type": "res", "id": req["id"], "ok": false})
		req = receive(t, ws, "sessions.resolve")
		if req["params"].(object)["key"] != "agent:main:acp-bridge:old" {
			t.Error("wrong retry")
		}
		respond(ws, req, object{"key": "resolved"})
	})
	if _, err := c.Select(context.Background(), "/work", "old"); err != nil || c.key != "resolved" {
		t.Fatal("resolve")
	}
	c.Close()
}
func TestAbsentToolPayload(t *testing.T) {
	s := newStream(func(u object) error {
		for _, key := range []string{"rawInput", "rawOutput"} {
			if _, ok := u[key]; ok {
				t.Fatal("unexpected", key)
			}
		}
		if u["sessionUpdate"] == "tool_call" && u["_meta"].(object)["toolName"] != "read" {
			t.Fatal("tool metadata")
		}
		return nil
	})
	for _, phase := range []string{"start", "result"} {
		if err := s.agent(object{"stream": "tool", "data": object{"phase": phase, "toolCallId": "id", "name": "read"}}); err != nil {
			t.Fatal(err)
		}
	}
	if !s.emitted {
		t.Fatal("no events")
	}
}
