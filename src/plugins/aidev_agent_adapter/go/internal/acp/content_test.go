package acp

import (
	"aidev/adapter/internal/protocol"
	"strings"
	"testing"
)

func TestTurnMessageConsent(t *testing.T) {
	for _, enabled := range []bool{true, false} {
		turn := Turn{Trace: NewTurnTrace(""), Text: "current user"}
		turn.Trace.EnableCapture(enabled)
		turn.Trace.captureOutput([]protocol.Event{{"type": "TEXT_MESSAGE_CONTENT", "delta": "Bea"}, {"type": "TEXT_MESSAGE_CONTENT", "delta": "rer private"}})
		rows := turn.Spans()
		root := rows[0]["attributes"].(object)
		invoke := rows[1]["attributes"].(object)
		if !enabled {
			if root["agent.session.input"] != nil || invoke["gen_ai.input.messages"] != nil || invoke["gen_ai.output.messages"] != nil {
				t.Fatal("disabled capture")
			}
		} else if root["agent.session.input"] != "current user" || !strings.Contains(invoke["gen_ai.input.messages"].(string), "current user") || strings.Contains(invoke["gen_ai.output.messages"].(string), "private") {
			t.Fatal("content policy")
		}
	}
}
