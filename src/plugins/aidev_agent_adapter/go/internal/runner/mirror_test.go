package runner

import "testing"

func TestMirrorOnlyNegotiatedAndBounded(t *testing.T) {
	m := &manager{}
	attrs := object{"tool.call_index": 2}
	batch := []object{{"span_id": "same", "attributes": attrs}}
	m.mirrorSpans(batch, "fallback")
	if len(m.spans) != 0 {
		t.Fatal("unnegotiated relay")
	}
	m.relay = true
	m.mirrorSpans(batch, "fallback")
	if len(m.spans) != 1 || m.spans[0]["span_id"] != "same" || m.spans[0]["attributes"].(object)["aidev.otel.export.status"] != "fallback" || len(attrs) != 1 {
		t.Fatal("changed original span or identity")
	}
	m.mirrorSpans(make([]object, 256), "fallback")
	if len(m.spans) != 1 {
		t.Fatal("unbounded relay")
	}
}

func TestChannelContentPolicy(t *testing.T) {
	for _, v := range []string{"", "on"} {
		t.Setenv("AIDEV_OTEL_CAPTURE_CONTENT", v)
		m := &manager{relay: true}
		attrs := object{"agent.session.input": "text", "gen_ai.tool.call.arguments": "args", "tool.name": "lookup"}
		rows := []object{{"attributes": attrs}}
		m.submitTurn(rows, "")
		m.mirrorSpans(rows, "fallback")
		if len(m.spans) != 2 {
			t.Fatal("expected direct and mirrored copies")
		}
		for _, span := range m.spans {
			got := span["attributes"].(object)
			if got["tool.name"] != "lookup" || (got["agent.session.input"] != nil) != (v == "on") || (got["gen_ai.tool.call.arguments"] != nil) != (v == "on") {
				t.Fatal("wrong channel policy")
			}
		}
		if len(attrs) != 3 {
			t.Fatal("mutated provider attributes")
		}
	}
}
