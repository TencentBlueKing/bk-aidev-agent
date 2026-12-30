package acp

import (
	"aidev/adapter/internal/protocol"
	"encoding/json"
	"strings"
	"testing"
)

func TestMappedToolSpanStatusAndPrivacy(t *testing.T) {
	for _, engine := range []string{"hermes", "opencode", "openclaw"} {
		tr := Turn{Trace: NewTurnTrace("")}
		mapper := protocol.NewMapper("run", "thread")
		for _, status := range []string{"completed", "failed", "running"} {
			for i := 0; i < 2; i++ {
				events, err := mapper.Update(object{"sessionUpdate": "tool_call", "toolCallId": status, "title": "lookup", "rawInput": "sensitive", "status": status})
				if err != nil {
					t.Fatal(err)
				}
				tr.Trace.observeTools(engine, engine == "openclaw", events)
			}
		}
		records := tr.Spans()
		if len(records) != 5 || records[2]["status"] != "OK" || records[3]["status"] != "ERROR" || records[4]["status"] != "ERROR" || records[2]["parent_span_id"] != records[1]["span_id"] {
			t.Fatal("tool lifecycle")
		}
		raw, _ := json.Marshal(records)
		if strings.Contains(string(raw), "maskedpayload") || strings.Contains(string(raw), "sensitive") {
			t.Fatal("input leaked")
		}
	}
}

func TestToolNameFromMetadataOnly(t *testing.T) {
	tr := Turn{Trace: NewTurnTrace("")}
	mapper := protocol.NewMapper("run", "thread")
	for _, id := range []string{"one", "two"} {
		update := object{"sessionUpdate": "tool_call", "toolCallId": id, "title": "private.txt", "status": "completed"}
		if id == "two" {
			update["_meta"] = object{"toolName": "read"}
			update["title"] = "read private.txt"
		}
		events, e := mapper.Update(update)
		if e != nil {
			t.Fatal(e)
		}
		tr.Trace.observeTools("openclaw", true, events)
	}
	rows := tr.Spans()
	b, _ := json.Marshal(rows)
	if len(rows) != 4 || strings.Contains(string(b), "private.txt") || rows[3]["attributes"].(object)["tool.name"] != "read" {
		t.Fatal("unsafe name")
	}
}

func TestToolTraceConsentAndFinality(t *testing.T) {
	for _, engine := range []string{"opencode", "hermes", "openclaw", "pi"} {
		for _, capture := range []bool{true, false} {
			tr := Turn{Trace: NewTurnTrace("")}
			tr.Trace.EnableCapture(capture)
			input := object{"query": "visible", "access_token": "private"}
			output := object{"result": "answer", "nested": `{"cookie":"maskedpayload"}`}
			if engine == "pi" {
				tr.Trace.beginTool("a", "search", nil)
				tr.Trace.toolContent("a", input, nil)
				tr.Trace.toolContent("a", nil, output)
				tr.Trace.endTool("a", true)
			} else {
				mapper := protocol.NewMapper("run", "session")
				for _, update := range []object{{"sessionUpdate": "tool_call", "toolCallId": "a", "title": "private", "rawInput": input, "rawOutput": "private", "status": "in_progress"}, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed", "rawOutput": output}} {
					events, e := mapper.Update(update)
					if e != nil {
						t.Fatal(e)
					}
					tr.Trace.observeTools(engine, engine == "openclaw", events)
				}
			}
			attrs := tr.Spans()[2]["attributes"].(object)
			raw, _ := json.Marshal(attrs)
			if strings.Contains(string(raw), "maskedpayload") || strings.Contains(string(raw), "private") || input["access_token"] != "private" || strings.Contains(string(raw), "visible") != capture || strings.Contains(string(raw), "answer") != capture || attrs["tool.input"] != attrs["gen_ai.tool.call.arguments"] {
				t.Fatal("tool consent", engine)
			}
		}
	}
}
