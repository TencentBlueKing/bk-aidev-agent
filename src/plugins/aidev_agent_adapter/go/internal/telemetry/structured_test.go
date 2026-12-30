package telemetry

import (
	"encoding/json"
	"strings"
	"testing"
	"unicode/utf8"
)

func TestStructuredTailBoundaries(t *testing.T) {
	entry := func(text string) record {
		return record{"role": "user", "parts": []any{record{"type": "text", "content": text}}}
	}
	for _, last := range []string{"last", strings.Repeat("长", 4096) + "last"} {
		attrs := record{}
		Structured(attrs, "gen_ai.input.messages", []any{entry(strings.Repeat("early", 200)), entry(last)}, 256)
		raw := attrs["gen_ai.input.messages"].(string)
		if !json.Valid([]byte(raw)) || !utf8.ValidString(raw) || utf8.RuneCountInString(raw) > 256 || len(raw) > 512 || strings.Contains(raw, "early") || !strings.Contains(raw, "last") || attrs["llm.input_truncated"] != true || attrs["llm.input_original_length"].(int) <= 256 {
			t.Fatal("invalid tail")
		}
	}
}

func TestToolPayloadNestedSecretsAndBinary(t *testing.T) {
	input := record{"query": "ok", "inline": record{"data": "maskedpayload", "mimeType": "image/png"}, "nested": `{"authorization":"maskedpayload","q":"search"}`, "deep": []any{record{"token": "maskedpayload", "url": "https://example.test/?signature=maskedpayload"}}}
	raw := ToolPayload(input, 81920)
	if !json.Valid([]byte(raw)) || strings.Contains(raw, "maskedpayload") || !strings.Contains(raw, "search") || !strings.Contains(raw, "ok") {
		t.Fatal("tool redaction")
	}
	if ToolPayload(strings.Repeat("x", 400), 128) != "[truncated]" {
		t.Fatal("over limit")
	}
	if input["inline"].(record)["data"] != "maskedpayload" {
		t.Fatal("changed original payload")
	}
}

func TestStructuredContentFilterAllDestinations(t *testing.T) {
	attrs := record{"gen_ai.tool.definitions": "hidden", "gen_ai.tool.call.arguments": "hidden", "gen_ai.tool.call.result": "hidden", "gen_ai.tool.description": "hidden", "tool.input": "hidden", "gen_ai.input.messages": "hidden", "gen_ai.output.messages": "hidden", "gen_ai.usage.input_tokens": 9}
	batch := []record{{"attributes": attrs}}
	out := FilterContent(batch, false)[0]["attributes"].(record)
	if len(out) != 1 || out["gen_ai.usage.input_tokens"] != 9 || len(attrs) != 8 {
		t.Fatal("scope or mutation")
	}
}
