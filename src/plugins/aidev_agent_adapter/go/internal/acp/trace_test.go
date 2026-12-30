package acp

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"aidev/adapter/internal/platform"
)

func TestTraceSampling(t *testing.T) {
	for _, raw := range []string{"bad", "00-00000000000000000000000000000000-2222222222222222-01", "00-11111111111111111111111111111111-0000000000000000-01"} {
		if tr := NewTurnTrace(raw); tr == nil || tr.parent != "" || len(tr.trace) != 32 {
			t.Fatal("invalid carrier reused")
		}
	}
	if NewTurnTrace("00-11111111111111111111111111111111-2222222222222222-00") != nil {
		t.Fatal("sampling ignored")
	}
	tr := NewTurnTrace("00-11111111111111111111111111111111-2222222222222222-01")
	if tr == nil || tr.carrier() != "00-11111111111111111111111111111111-"+tr.invoke+"-01" {
		t.Fatal("wrong outgoing parent")
	}
}
func TestTraceBoundedAndMetadataOnly(t *testing.T) {
	tr := Turn{Trace: NewTurnTrace(""), Config: platform.Config{Engine: "pi"}, Text: "private prompt"}
	for i := 0; i < 300; i++ {
		tr.Trace.beginTool(string(rune(i)), "private tool payload", nil)
	}
	spans := tr.Spans()
	if len(spans) != 256 || spans[2]["status"] != "ERROR" || spans[0]["status"] != "ERROR" {
		t.Fatal("unbounded or unfinished spans")
	}
	raw, e := json.Marshal(spans)
	if e != nil || strings.Contains(string(raw), "private") {
		t.Fatal("leaked content")
	}
}

func TestOTLPRealChatDoesNotExportReplayOrPrompt(t *testing.T) {
	c, s, j := setup(t)
	var count, metrics int32
	collector := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(r.Body)
		if r.URL.Path == "/prefix/v1/metrics" {
			if err != nil || !bytes.Contains(body, []byte("aidev_adapter_acp_runs")) || bytes.Contains(body, []byte("sensitive prompt")) {
				t.Error("unexpected metric")
			}
			atomic.AddInt32(&metrics, 1)
			return
		}
		atomic.AddInt32(&count, 1)
		if err != nil || r.URL.Path != "/prefix/v1/traces" || !bytes.Contains(body, []byte("agent.execution")) || !bytes.Contains(body, []byte("invoke_agent")) || bytes.Contains(body, []byte("sensitive prompt")) {
			t.Error("unexpected trace")
		}
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer collector.Close()
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", collector.URL+"/prefix/")
	for _, key := range []string{"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"} {
		t.Setenv(key, "")
	}
	for i := 0; i < 2; i++ {
		if err := Chat(context.Background(), c, s, j, "r", "t", "sensitive prompt", 0, io.Discard); err != nil {
			t.Fatal(err)
		}
	}
	if atomic.LoadInt32(&count) != 1 || atomic.LoadInt32(&metrics) != 1 {
		t.Fatal("duplicate or missing export")
	}
}

func TestQueueTraceAndIdentity(t *testing.T) {
	t.Setenv("AIDEV_TRACE_IDENTITY", `{"aidev.engine.version":"v1","aidev.username":"operator","aidev.sandbox.id":"box","aidev.engine_code":"other","unknown":"private"}`)
	tr := Turn{Trace: NewTurnTrace("00-11111111111111111111111111111111-2222222222222222-01"), Run: "r", Thread: "s", Config: platform.Config{Engine: "pi", Agent: "code"}}
	tr.Trace.Queue(123, "vendor=ok")
	rows := tr.Spans()
	if len(rows) != 3 || rows[2]["name"] != "turn.queue" || rows[2]["start_ns"] != int64(123) || rows[2]["end_ns"] != rows[0]["start_ns"] || rows[2]["parent_span_id"] != "2222222222222222" {
		t.Fatal("queue parent or times")
	}
	for _, row := range rows {
		a := row["attributes"].(object)
		if a["unknown"] != nil || a["aidev.engine_version"] != "v1" || a["aidev.engine_code"] != "pi" || a["aidev.sandbox.id"] != "box" || a["gen_ai.agent.id"] != nil || row["tracestate"] != "vendor=ok" {
			t.Fatal("trace identity")
		}
	}
	tr.Trace = NewTurnTrace("")
	tr.Trace.Queue(1<<62, "bad\nstate")
	rows = tr.Spans()
	if len(rows) != 2 || rows[0]["tracestate"] != nil {
		t.Fatal("unsafe queue input")
	}
}

func TestTraceToolResponseBinding(t *testing.T) {
	tr := NewTurnTrace("")
	tr.startTool("call1", "docs/read", "hermes", "acp", nil)
	tr.startTool("call2", "/private/file", "hermes", "acp", nil)
	tr.addModels([]object{{"name": "chat_model.generate", "span_id": "1122334455667788", "attributes": object{"gen_ai.response.tool_call_ids": []string{"call1"}}}})
	rows := (Turn{Trace: tr, Config: platform.Config{Engine: "hermes"}}).Spans()
	if len(rows) != 5 {
		t.Fatal("unexpected queue or dropped spans")
	}
	first := rows[2]["attributes"].(object)
	second := rows[3]["attributes"].(object)
	if first["gen_ai.tool.name"] != "docs/read" || first["aidev.model.span_id"] != "1122334455667788" || second["gen_ai.tool.name"] != nil || second["aidev.model.span_id"] != nil {
		t.Fatal("tool association")
	}
}
