package protocol

import (
	"encoding/json"
	"strings"
	"testing"
)

func types(t *testing.T, events []Event, want string) {
	t.Helper()
	var got []string
	for _, e := range events {
		got = append(got, e["type"].(string))
	}
	if strings.Join(got, " ") != want {
		t.Fatalf("events %v, want %s", got, want)
	}
}
func update(t *testing.T, m *Mapper, u object) []Event {
	t.Helper()
	events, err := m.Update(u)
	if err != nil {
		t.Fatal(err)
	}
	return events
}
func chunk(id, text string) object {
	return object{"sessionUpdate": "agent_message_chunk", "messageId": id, "content": object{"type": "text", "text": text}}
}

func TestText(t *testing.T) {
	m := NewMapper("r", "t")
	types(t, update(t, m, chunk("a", "")), "")
	first := update(t, m, chunk("a", "你"))
	types(t, first, "TEXT_MESSAGE_START TEXT_MESSAGE_CONTENT")
	if first[0]["messageId"] != "r:message:1" || first[1]["delta"] != "你" {
		t.Fatal(first)
	}
	types(t, update(t, m, chunk("a", "好")), "TEXT_MESSAGE_CONTENT")
	types(t, update(t, m, object{"sessionUpdate": "plan"}), "CUSTOM")
	types(t, update(t, m, chunk("b", "new")), "TEXT_MESSAGE_END TEXT_MESSAGE_START TEXT_MESSAGE_CONTENT")
	reason := "end_turn"
	tail, err := m.Finish(&reason, "")
	if err != nil {
		t.Fatal(err)
	}
	types(t, tail, "TEXT_MESSAGE_END RUN_FINISHED")
	types(t, update(t, m, chunk("a", "late")), "")
	again, err := m.Finish(nil, "error")
	if err != nil || len(again) != 0 {
		t.Fatal(again, err)
	}
}

func TestTool(t *testing.T) {
	m := NewMapper("r", "t")
	update(t, m, chunk("a", "before"))
	if _, err := m.Update(object{"sessionUpdate": "tool_call"}); err == nil {
		t.Fatal("accepted missing id")
	}
	start := update(t, m, object{"sessionUpdate": "tool_call", "toolCallId": "x", "rawInput": object{"a": 1}})
	types(t, start, "TEXT_MESSAGE_END TOOL_CALL_START CUSTOM")
	end := object{"sessionUpdate": "tool_call_update", "toolCallId": "x", "rawInput": object{"a": 2}, "status": "failed", "rawOutput": "bad"}
	tail := update(t, m, end)
	types(t, tail, "CUSTOM TOOL_CALL_ARGS TOOL_CALL_END TOOL_CALL_RESULT")
	var result object
	if json.Unmarshal([]byte(tail[3]["content"].(string)), &result) != nil || result["status"] != "failed" || result["output"] != "bad" || tail[1]["delta"] != "{\"a\":2}" {
		t.Fatal(tail)
	}
	after := update(t, m, chunk("a", "after"))
	if after[0]["messageId"] != "r:message:2" {
		t.Fatal(after)
	}
	types(t, update(t, m, end), "")
}

func TestRecoverEveryPrefix(t *testing.T) {
	m := NewMapper("r", "t")
	events := []Event{{"type": "RUN_STARTED"}}
	events = append(events, update(t, m, chunk("a", "before"))...)
	events = append(events, update(t, m, object{"sessionUpdate": "tool_call", "toolCallId": "x", "status": "completed", "content": "partial"})...)
	for n := 0; n <= len(events); n++ {
		b, err := json.Marshal(events[:n])
		if err != nil {
			t.Fatal(err)
		}
		var saved []Event
		if err = json.Unmarshal(b, &saved); err != nil {
			t.Fatal(err)
		}
		tail, err := Abort(saved, "r", "t", "EXECUTION_UNKNOWN", "restart")
		if err != nil {
			t.Fatal(err)
		}
		all := append(saved, tail...)
		counts := map[any]int{}
		for _, e := range all {
			counts[e["type"]]++
		}
		if counts["RUN_STARTED"] != 1 || counts["RUN_ERROR"] != 1 || counts["TEXT_MESSAGE_START"] != counts["TEXT_MESSAGE_END"] {
			t.Fatal(n, all)
		}
		for _, kind := range []string{"TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"} {
			if counts[kind] != counts["TOOL_CALL_START"] {
				t.Fatal(n, kind, all)
			}
		}
		again, err := Abort(all, "r", "t", "error", "restart")
		if err != nil || len(again) != 0 {
			t.Fatal(n, again, err)
		}
	}
}

func TestInterruptedTools(t *testing.T) {
	m := NewMapper("r", "t")
	for _, id := range []string{"z", "a"} {
		update(t, m, object{"sessionUpdate": "tool_call_update", "toolCallId": id})
	}
	tail, err := m.Finish(nil, "CANCELLED")
	if err != nil {
		t.Fatal(err)
	}
	types(t, tail, "TOOL_CALL_ARGS TOOL_CALL_END TOOL_CALL_RESULT TOOL_CALL_ARGS TOOL_CALL_END TOOL_CALL_RESULT RUN_ERROR")
	if tail[0]["toolCallId"] != "r:tool:1" || tail[3]["toolCallId"] != "r:tool:2" || tail[6]["code"] != "CANCELLED" {
		t.Fatal(tail)
	}
}
