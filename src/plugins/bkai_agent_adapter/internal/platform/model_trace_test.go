package platform

import (
	"aidev/adapter/internal/telemetry"
	"context"
	"encoding/json"
	"strings"
	"testing"
)

func TestModelTraceTextScope(t *testing.T) {
	for _, stream := range []bool{true, false} {
		var got []object
		ctx := context.WithValue(context.Background(), turnParent{}, "00-11111111111111111111111111111111-2222222222222222-01")
		obs := observeModel(ctx, "pi", "model", func(rows []object) { got = rows })
		obs.captureInput(object{"messages": []any{object{"role": "system", "content": "Authorization: Bearer private"}, object{"role": "user", "content": "history"}, object{"role": "user", "content": "latest"}, object{"role": "tool", "content": "password=private"}}})
		obs.sse = stream
		if stream {
			obs.chunk([]byte("data: " + `{"choices":[{"delta":{"content":"hel"}}]}` + "\n"))
			obs.chunk([]byte("data: " + `{"choices":[{"delta":{"content":"lo"}}]}` + "\n"))
		} else {
			obs.chunk([]byte(`{"choices":[{"message":{"content":"hello"}}]}`))
		}
		if stream {
			obs.chunk([]byte("data: [DONE]\n"))
		}
		obs.ok = true
		obs.finish()
		encoded, _ := json.Marshal(got)
		if len(got) != 1 || strings.Contains(string(encoded), "private") {
			t.Fatal("unexpected context")
		}
		filtered, _ := json.Marshal(telemetry.FilterContent(got, false))
		if strings.Contains(string(filtered), "history") || strings.Contains(string(filtered), "latest") || strings.Contains(string(filtered), "hello") {
			t.Fatal("history escaped capture policy")
		}
		attrs := got[0]["attributes"].(object)
		if !strings.Contains(attrs["gen_ai.input.messages"].(string), "history") {
			t.Fatal("missing authorized history")
		}
		if !strings.Contains(attrs["gen_ai.input.messages"].(string), "latest") || !strings.Contains(attrs["gen_ai.output.messages"].(string), "hello") {
			t.Fatal("missing text")
		}
	}
}

func TestModelInputHistoryAndToolDefinitions(t *testing.T) {
	data := []byte(`{"messages":[
 {"role":"developer","content":"instructions"},
 {"role":"user","content":["first",{"type":"text","text":"second"},{"type":"image_url","image_url":{"url":"https://example.org/image?sig=private#private"}},{"type":"image_url","image_url":{"url":"data:image/png;base64,private"}}]},
 {"role":"assistant","tool_calls":[{"id":"a","function":{"name":"read","arguments":"{\"q\":1,\"password\":\"private\"}"}}]},
 {"role":"function","tool_call_id":"a","content":{"result":"safe","headers":{"x":"private"}}}],
 "tools":[{"type":"function","function":{"name":"read","description":"reads","parameters":{"type":"object","default":{"api_key":"private"}}}}],
 "functions":[{"name":"write","description":"writes"}]}`)
	body, e := parsePayload(data)
	must(t, e)
	before, _ := json.Marshal(body)
	attrs := object{}
	o := &modelObservation{root: object{"attributes": attrs}}
	o.captureInput(body.(object))
	after, _ := json.Marshal(body)
	if string(before) != string(after) {
		t.Fatal("mutated request")
	}
	raw, _ := json.Marshal(attrs)
	if strings.Contains(string(raw), "private") {
		t.Fatal("unredacted nested value")
	}
	var messages, definitions []object
	must(t, json.Unmarshal([]byte(attrs["gen_ai.input.messages"].(string)), &messages))
	must(t, json.Unmarshal([]byte(attrs["gen_ai.tool.definitions"].(string)), &definitions))
	if len(messages) != 4 || messages[0]["role"] != "system" || messages[3]["role"] != "tool" || len(definitions) != 2 || definitions[1]["name"] != "write" {
		t.Fatal("history structure")
	}
	blocks := messages[1]["parts"].([]any)
	if len(blocks) != 4 || blocks[2].(object)["uri"] != "https://example.org/image" || blocks[3].(object)["uri"] != "[redacted]" {
		t.Fatal("image representation")
	}
	call := messages[2]["parts"].([]any)[0].(object)
	reply := messages[3]["parts"].([]any)[0].(object)
	if call["id"] != "a" || call["name"] != "read" || call["arguments"].(object)["q"] != float64(1) || reply["id"] != "a" || !strings.Contains(reply["response"].(string), "safe") {
		t.Fatal("lost tool binding")
	}
}

func TestModelOutputInterleavedTools(t *testing.T) {
	attrs := object{}
	o := &modelObservation{root: object{"attributes": attrs}, sse: true, output: &modelOutput{choices: map[int]*modelChoice{}}}
	for _, frame := range []string{
		`{"choices":[{"index":1,"delta":{"content":"second"}},{"index":0,"delta":{"reasoning_content":"reason","tool_calls":[{"index":1,"id":"b","function":{"name":"list","arguments":"{}"}},{"index":0,"id":"a","function":{"name":"lo","arguments":"{\"pass"}}]}}]}`,
		`{"choices":[{"index":0,"delta":{"content":"first","tool_calls":[{"index":0,"function":{"name":"okup","arguments":"word\":\"private\",\"q\":2}"}}]}}]}`,
	} {
		wire := []byte("data: " + frame + "\r\n")
		for _, b := range wire {
			o.chunk([]byte{b})
		}
	}
	o.output.Output(attrs)
	text := attrs["gen_ai.output.messages"].(string)
	var out []object
	must(t, json.Unmarshal([]byte(text), &out))
	if strings.Contains(text, "private") || len(out) != 2 {
		t.Fatal("leak or choice loss")
	}
	parts := out[0]["parts"].([]any)
	if len(parts) != 4 || parts[0].(object)["type"] != "reasoning" || parts[1].(object)["content"] != "first" || parts[2].(object)["name"] != "lookup" || parts[2].(object)["arguments"].(object)["q"] != float64(2) || parts[3].(object)["id"] != "b" {
		t.Fatal("stream order or arguments")
	}
}

func TestModelOutputBrokenStreamDoesNotExposeFragments(t *testing.T) {
	attrs := object{}
	o := &modelObservation{root: object{"attributes": attrs}, sse: true, output: &modelOutput{choices: map[int]*modelChoice{}}}
	o.chunk([]byte("data: {\"choices\":[{\"delta\":{\"content\":\"fragment\"}}]}\ndata: {broken\ndata: [DONE]\n"))
	o.output.Output(attrs)
	if attrs["gen_ai.output.messages"] != nil || attrs["llm.output_truncated"] != true {
		t.Fatal("published a partial stream")
	}
	if modelCall("a", "probe", `{"key":"unfinished`)["arguments"] != "[redacted]" {
		t.Fatal("partial argument")
	}
}

func TestModelResponseMetadata(t *testing.T) {
	for _, tc := range []struct{ data, why string }{
		{"data: " + `{"id":"resp","model":"actual","choices":[{"finish_reason":"tool_calls","delta":{"tool_calls":[{"id":"tool1"}]}}],"usage":{"prompt_tokens_details":{"cached_tokens":9}}}` + "\n", ""},
		{"data: {}\n", "model_truncated"}, {"event: error\ndata: {}\ndata: [DONE]\n", "model_stream"},
	} {
		var got []object
		ctx := context.WithValue(context.Background(), turnParent{}, "00-11111111111111111111111111111111-2222222222222222-01")
		o := observeModel(ctx, "pi", "m", func(r []object) { got = r })
		o.requestMetadata(object{"stream": true, "max_tokens": json.Number("37")})
		o.sse = true
		o.chunk([]byte(tc.data))
		o.ok = true
		o.finish()
		a := got[0]["attributes"].(object)
		if tc.why != "" {
			if got[0]["status"] != "ERROR" || a["error.type"] != tc.why {
				t.Fatal(got)
			}
			continue
		}
		if a["gen_ai.response.id"] != "resp" || a["gen_ai.response.model"] != "actual" || a["gen_ai.request.max_tokens"] != int64(37) || a["gen_ai.usage.cache_read.input_tokens"] != int64(9) || a["gen_ai.response.tool_call_ids"].([]string)[0] != "tool1" {
			t.Fatal(a)
		}
	}
}

func TestModelAttemptFailures(t *testing.T) {
	ctx := context.WithValue(context.Background(), turnParent{}, "00-11111111111111111111111111111111-2222222222222222-01")
	for _, tc := range []struct {
		status     int
		sse, ok    bool
		data, want string
	}{
		{400, false, false, `{"error":"bad"}`, "model_http"},
		{503, true, false, "event:error\n", "model_http"},
		{200, true, true, "event:error\ndata: [DONE]\n", "model_stream"},
		{200, true, false, "data: {}\n", "model_truncated"},
		{200, false, false, "{", "model_transport"},
		{200, false, true, `{"error":"bad"}`, "model_stream"},
		{0, false, false, "", "model_transport"},
	} {
		o := observeModel(ctx, "pi", "a", func([]object) {})
		o.begin(ctx, "a", true)
		o.sse = true
		o.attempt["attributes"].(object)["http.response.status_code"] = 503
		first := o.attempt
		o.fallback("b")
		o.begin(ctx, "b", true)
		if o.sse || first["status_message"] != "model_http" {
			t.Fatal("stale attempt")
		}
		if tc.status != 0 {
			o.attempt["attributes"].(object)["http.response.status_code"] = tc.status
		}
		o.sse = tc.sse
		o.ok = tc.ok
		o.chunk([]byte(tc.data))
		o.finish()
		for _, span := range []object{o.root, o.attempt} {
			if span["status_message"] != tc.want || span["attributes"].(object)["error.type"] != tc.want {
				t.Fatal(tc, span)
			}
		}
	}
}
