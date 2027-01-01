package platform_test

import (
	"aidev/adapter/internal/runner"
	"bytes"
	"context"
	"github.com/gorilla/websocket"
	"net/http"
	"net/http/httptest"
	"os"

	"path/filepath"
	"strings"
	"testing"
	"time"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
)

func TestHermesACPAndBuiltin(t *testing.T) {
	t.Setenv("AIDEV_ENGINE_UID", "")
	c, s := platform.HermesFixture(t)

	c.Command = []string{os.Args[0], "hermes-peer"}
	c.Timeout = 8
	j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	for _, id := range []string{"one", "two", "two", "same", "refused", "after"} {
		delete(c.EngineEnv, "TEST_REFUSE_REBIND")
		if id == "same" {
			c.EngineEnv["TEST_SAME_MODEL"] = "1"
		}
		if id == "refused" {
			c.EngineEnv["TEST_REFUSE_REBIND"] = "1"
		}
		var out bytes.Buffer
		if e = acp.Chat(context.Background(), c, s, j, id, "thread", "question", 0, &out); e != nil {
			t.Fatal(e)
		}
		data := out.String()
		if id == "refused" {
			if !strings.Contains(data, "ACP_NOT_DISPATCHED") || strings.Contains(data, "hermes-answer") {
				t.Fatal("unconfirmed model dispatched")
			}
		} else {
			for _, want := range []string{"knowledge_rag_result", "hermes-answer", "RUN_FINISHED"} {
				if !strings.Contains(data, want) {
					t.Fatalf("%s missing %s, pre-dispatch error=%t", id, want, strings.Contains(data, "ACP_NOT_DISPATCHED"))
				}
			}
		}
		if _, e = os.Lstat(filepath.Join(c.Root, "hermes-runtime", "config.yaml")); !os.IsNotExist(e) {
			t.Fatal("live profile retained")
		}
	}
}

func TestHermesRunner(t *testing.T)    { hermesRunner(t, false) }
func TestHermesSpanRelay(t *testing.T) { hermesRunner(t, true) }
func hermesRunner(t *testing.T, relay bool) {
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
	t.Setenv("AIDEV_ENGINE_UID", "")
	c, s := platform.HermesFixture(t)

	c.Command = []string{os.Args[0], "hermes-peer"}
	c.Timeout = 8
	j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	accept := make(chan *websocket.Conn, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, err := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		select {
		case accept <- ws:
		default:
			ws.Close()
		}
	}))
	defer server.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	done := make(chan error, 1)
	go func() {
		done <- runner.Serve(ctx, runner.Settings{Config: c, Snapshot: s, Journal: j, Ticket: "fixture", Sandbox: "sandbox", URL: "ws" + strings.TrimPrefix(server.URL, "http")})
	}()
	defer func() {
		cancel()
		select {
		case err := <-done:
			if err != context.Canceled {
				t.Error(err)
			}
		case <-time.After(4 * time.Second):
			t.Error("runner leaked")
		}
	}()
	var ws *websocket.Conn
	select {
	case ws = <-accept:
	case <-ctx.Done():
		t.Fatal("no registration")
	}
	defer ws.Close()
	read := func() record {
		t.Helper()
		ws.SetReadDeadline(time.Now().Add(5 * time.Second))
		var f record
		if e := ws.ReadJSON(&f); e != nil {
			t.Fatal(e)
		}
		return f
	}
	send := func(kind string, extra record) {
		t.Helper()
		frame := record{"type": kind, "epoch": 1, "session_code": "thread", "run_id": "run"}
		for k, v := range extra {
			frame[k] = v
		}
		if e := ws.WriteJSON(frame); e != nil {
			t.Fatal(e)
		}
	}
	if read()["type"] != "runner.register" {
		t.Fatal("not registered")
	}
	send("runner.ready", record{"session_binding": true, "session_binding_ack": true, "span_relay": relay})
	send("chat.submit", record{"text": "question", "queued_ns": 123, "serving_trace": record{"traceparent": "00-11111111111111111111111111111111-3333333333333333-01"}, "traceparent": "00-11111111111111111111111111111111-2222222222222222-01"})
	bound, knowledge := false, false
	var kinds []string
	var callID string
	var last, spans record
	for seq := 1; seq <= 64; {
		f := read()
		if relay && f["type"] == "runner.spans" {
			spans = f
			continue
		}
		if f["type"] == "session.bound" {
			if f["remote_session_id"] != "sid" {
				t.Fatal("wrong remote")
			}
			bound = true
			send("session.bound.ack", record{"remote_session_id": "sid"})
			continue
		}
		if f["type"] != "session.event" || f["sequence"] != float64(seq) {
			t.Fatal("event ordering")
		}
		send("event.ack", record{"sequence": seq})
		event := f["event"].(record)
		if kind, _ := event["type"].(string); strings.HasPrefix(kind, "TOOL_CALL_") {
			kinds = append(kinds, kind)
			if callID == "" {
				callID, _ = event["toolCallId"].(string)
			}
			if callID == "" || callID != event["toolCallId"] {
				t.Fatal("tool identity")
			}
			if kind == "TOOL_CALL_ARGS" && !strings.Contains(event["delta"].(string), "[redacted]") {
				t.Fatal("reference key exposed")
			}
		}
		if event["name"] == "knowledge_rag_result" {
			knowledge = true
		}
		if event["type"] == "RUN_ERROR" {
			t.Fatal("failed turn")
		}
		if event["type"] == "RUN_FINISHED" {
			last = f
			break
		}
		seq++
	}
	if strings.Join(kinds, ",") != "TOOL_CALL_START,TOOL_CALL_ARGS,TOOL_CALL_END,TOOL_CALL_RESULT" {
		t.Fatal("tool events", kinds)
	}
	if !bound || !knowledge || last == nil {
		t.Fatal("incomplete stream")
	}
	if relay {
		if spans == nil {
			spans = read()
		}
		records, ok := spans["spans"].([]any)
		if spans["type"] != "runner.spans" || !ok || len(records) != 6 {
			t.Fatal("missing trace", len(records))
		}
		root, invoke := records[0].(record), records[1].(record)
		queue, tool, model := records[2].(record), records[3].(record), records[4].(record)
		if tool["name"] != "tool.execution" || tool["parent_span_id"] != invoke["span_id"] || tool["trace_id"] != root["trace_id"] || tool["status"] != "OK" || tool["attributes"].(record)["gen_ai.tool.name"] != "knowledge_retrieval" {
			t.Fatal("tool span")
		}

		if queue["name"] != "turn.queue" || queue["parent_span_id"] != root["parent_span_id"] || queue["start_ns"] != float64(123) || queue["end_ns"] != root["start_ns"] {
			t.Fatal("queue identity or timing")
		}
		if records[5].(record)["name"] != "chat_model.generate" {
			t.Fatal("missing second model turn")
		}
		if model["name"] != "chat_model.generate" || model["parent_span_id"] != invoke["span_id"] || model["trace_id"] != root["trace_id"] || model["status"] != "OK" {
			t.Fatal("model span")
		}
		if root["trace_id"] != "11111111111111111111111111111111" || root["parent_span_id"] != "2222222222222222" || root["span_id"] != invoke["parent_span_id"] || invoke["status"] != "OK" {
			t.Fatal("broken parent chain")
		}
	}
	send("session.close", nil)
	send("chat.resume", record{"after": last["sequence"].(float64) - 1, "remote_session_id": "sid"})
	if f := read(); f["eventId"] != last["eventId"] || f["sequence"] != last["sequence"] {
		t.Fatal("cursor replay mismatch")
	}
}

func TestHermesReuse(t *testing.T) {
	t.Setenv("AIDEV_ENGINE_UID", "")
	c, s := platform.ManagedHermesFixture(t)

	c.Command = []string{os.Args[0], "hermes-peer"}
	c.HermesGateway = []string{os.Args[0], "gateway", "run"}
	c.Timeout = 8
	j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	r := acp.NewResident(context.Background())
	defer r.Close()
	home := filepath.Join(c.Root, "hermes-runtime")
	run := func(id string, starts int) {
		t.Helper()
		tr := acp.Turn{Config: c, Snapshot: s, Resident: r, Journal: j, Run: id, Thread: "thread", Text: "question"}
		if ok, e := tr.Claim(); !ok || e != nil {
			t.Fatal("claim failed", id)
		}
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		if e = tr.Execute(ctx, func() error { return nil }); e != nil {
			t.Fatal(e)
		}
		batch, e := j.Replay(id, 0)
		if e != nil || len(batch) == 0 || batch[len(batch)-1].Event["type"] != "RUN_FINISHED" {
			t.Fatal("turn failed", id)
		}
		raw, e := os.ReadFile(filepath.Join(home, "starts"))
		if e != nil || string(raw) != strings.Repeat("start\n", starts) {
			t.Fatal("gateway launch count", id, bytes.Count(raw, []byte("\n")))
		}
	}
	run("first", 1)
	run("reuse", 1)
	if handoff := r.ExportHermes(context.Background()); handoff == nil || handoff.Hermes == nil || handoff.PID <= 1 {
		t.Fatal("missing managed gateway")
	} else {
		_, release, e := handoff.Export("test")
		if e != nil {
			t.Fatal(e)
		}
		release()
		run("resumed-after-failed-exec", 1)
	}
	if e = os.WriteFile(filepath.Join(home, "exit"), nil, 0600); e != nil {
		t.Fatal(e)
	}
	run("recover", 2)
	run("warm", 2)
	c.Generation++
	run("generation", 3)
	c.EngineEnv["TEST_SAME_MODEL"] = "1"
	run("env", 4)
	r.Close()
	run("reload", 5)
	if e = os.WriteFile(filepath.Join(home, "config.yaml"), []byte("{}"), 0600); e != nil {
		t.Fatal(e)
	}
	run("tamper", 6)
	s.UpdateToken("rotated")
	s.UpdateToken("test-token")
	run("rotated", 6)
	r.Close()
	for _, name := range []string{"gateway.sock", "config.yaml"} {
		if _, e = os.Lstat(filepath.Join(home, name)); !os.IsNotExist(e) {
			t.Fatal("leaked", name)
		}
	}
}
