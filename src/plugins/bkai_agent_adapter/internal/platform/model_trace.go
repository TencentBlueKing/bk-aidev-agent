package platform

import (
	"aidev/adapter/internal/telemetry"
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"strings"
	"time"
)

// Structured content is allocated only on explicitly enabled turns.
// Keep at most one bounded SSE line, even when a peer never sends a newline.
type modelObservation struct {
	complete                 bool
	finishReasons, callIDs   []string
	output                   *modelOutput
	trace, engine            string
	root, attempt            object
	rows                     []object
	submit                   func([]object)
	start                    time.Time
	line                     []byte
	dropped, sse, failed, ok bool
}

func (o *modelObservation) span(name, parent, model string) object {
	var id [8]byte
	if _, err := rand.Read(id[:]); err != nil {
		return nil
	}
	attrs := object{"aidev.engine_code": o.engine, "gen_ai.request.model": model}
	row := object{"trace_id": o.trace, "span_id": hex.EncodeToString(id[:]), "parent_span_id": parent, "name": name, "kind": "CLIENT", "attributes": attrs, "start_ns": time.Now().UnixNano(), "status_message": ""}
	o.rows = append(o.rows, row)
	return row
}
func observeModel(ctx context.Context, engine, model string, submit func([]object)) *modelObservation {
	carrier, _ := ctx.Value(turnParent{}).(string)
	if submit == nil || len(carrier) != 55 {
		return nil
	}
	o := &modelObservation{trace: carrier[3:35], engine: engine, submit: submit, start: time.Now()}
	o.root = o.span("chat_model.generate", carrier[36:52], model)
	if o.root == nil {
		return nil
	}
	o.root["attributes"].(object)["gen_ai.provider.name"] = "bkaidev"
	o.root["attributes"].(object)["gen_ai.operation.name"] = "chat"
	return o
}
func (o *modelObservation) begin(ctx context.Context, model string, switchable bool) context.Context {
	if o == nil {
		return ctx
	}
	o.attempt = o.root
	if switchable {
		if a := o.span("adapter.model.request", o.root["span_id"].(string), model); a != nil {
			o.attempt = a
		}
	}
	return context.WithValue(ctx, turnParent{}, "00-"+o.trace+"-"+o.attempt["span_id"].(string)+"-01")
}
func (o *modelObservation) fallback(next string) {
	if o == nil {
		return
	}
	now := time.Now().UnixNano()
	if o.attempt["span_id"] != o.root["span_id"] {
		o.attempt["status"] = "ERROR"
		markModelFailure(o.attempt, o.reason())
		o.attempt["end_ns"] = now
	}
	// Switching is allowed only before any body bytes were forwarded.
	o.line = nil
	o.sse, o.failed, o.complete, o.dropped, o.ok = false, false, false, false, false
	o.finishReasons, o.callIDs = nil, nil
	o.attempt = nil
	f := o.span("adapter.model.fallback", o.root["span_id"].(string), next)
	if f != nil {
		f["kind"] = "INTERNAL"
		f["end_ns"] = time.Now().UnixNano()
		f["status"] = "OK"
	}
}
func (o *modelObservation) chunk(b []byte) {
	if o == nil {
		return
	}
	for len(b) > 0 {
		n := len(b)
		if o.sse {
			if i := bytes.IndexByte(b, '\n'); i >= 0 {
				n = i + 1
			}
		}
		if len(o.line)+n > 256<<10 {
			o.dropped = true
			o.output = nil
		}
		if !o.dropped {
			o.line = append(o.line, b[:n]...)
		}
		if o.sse && b[n-1] == '\n' {
			o.consume()
		}
		b = b[n:]
	}
}
func (o *modelObservation) consume() {
	line := bytes.TrimSpace(o.line)
	o.line = o.line[:0]
	if o.dropped {
		o.dropped = false
		return
	}
	if o.sse {
		if bytes.HasPrefix(line, []byte("event:")) && bytes.Equal(bytes.TrimSpace(line[6:]), []byte("error")) {
			o.failed = true
		}
		if !bytes.HasPrefix(line, []byte("data:")) {
			return
		}
		line = bytes.TrimSpace(line[5:])
		if bytes.Equal(line, []byte("[DONE]")) {
			o.complete = true
			return
		}
	}
	type call struct {
		ID string `json:"id"`
	}
	var event struct {
		ID      string                     `json:"id"`
		Model   string                     `json:"model"`
		Error   json.RawMessage            `json:"error"`
		Usage   map[string]json.RawMessage `json:"usage"`
		Choices []struct {
			Finish  string `json:"finish_reason"`
			Message struct {
				Calls []call `json:"tool_calls"`
			} `json:"message"`
			Delta struct {
				Content string `json:"content"`
				Tools   []call `json:"tool_calls"`
			} `json:"delta"`
		} `json:"choices"`
	}
	if json.Unmarshal(line, &event) != nil {
		if o.sse && len(line) > 0 {
			o.failed = true
		}
		if len(line) > 0 && !bytes.Equal(line, []byte("[DONE]")) && o.output != nil {
			o.output.dropped = true
		}
		return
	}
	if len(event.Error) > 0 && string(event.Error) != "null" {
		o.failed = true
	}
	attrs := o.root["attributes"].(object)
	for _, key := range []string{"prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"} {
		var n int64
		if raw := event.Usage[key]; len(raw) > 0 && raw[0] != 'n' && json.Unmarshal(raw, &n) == nil && n >= 0 {
			key = strings.ReplaceAll(strings.ReplaceAll(key, "prompt", "input"), "completion", "output")
			attrs["gen_ai.usage."+key] = n
		}
	}
	for k, v := range map[string]string{"id": event.ID, "model": event.Model} {
		if v != "" && len(v) <= 256 && telemetry.SafeText(v) == v {
			attrs["gen_ai.response."+k] = v
		}
	}
	for _, detail := range []string{"prompt_tokens_details", "input_tokens_details", "completion_tokens_details", "output_tokens_details", ""} {
		var usage map[string]json.RawMessage
		if detail == "" {
			usage = event.Usage
		} else if json.Unmarshal(event.Usage[detail], &usage) != nil {
			continue
		}
		for k, key := range map[string]string{"cached_tokens": "cache_read.input_tokens", "cache_read_input_tokens": "cache_read.input_tokens", "cache_creation_input_tokens": "cache_write.input_tokens", "reasoning_tokens": "reasoning.output_tokens"} {
			var n int64
			if raw := usage[k]; len(raw) > 0 && raw[0] != 'n' && json.Unmarshal(raw, &n) == nil && n >= 0 {
				attrs["gen_ai.usage."+key] = n
			}
		}
	}
	const first = "gen_ai.response.time_to_first_chunk"
	o.output.collect(line, o.sse)
	for _, choice := range event.Choices {
		if choice.Finish != "" && len(choice.Finish) <= 64 && len(o.finishReasons) < 16 && telemetry.SafeText(choice.Finish) == choice.Finish {
			o.finishReasons = append(o.finishReasons, choice.Finish)
			attrs["gen_ai.response.finish_reasons"] = o.finishReasons
		}
		for _, calls := range [][]call{choice.Message.Calls, choice.Delta.Tools} {
			for _, c := range calls {
				if c.ID != "" && len(c.ID) <= 128 && len(o.callIDs) < 128 && telemetry.SafeText(c.ID) == c.ID {
					o.callIDs = append(o.callIDs, c.ID)
					attrs["gen_ai.response.tool_call_ids"] = o.callIDs
				}
			}
		}
		if o.sse && attrs[first] == nil && (choice.Delta.Content != "" || len(choice.Delta.Tools) > 0) {
			attrs[first] = time.Since(o.start).Seconds()
		}
	}
}
func (o *modelObservation) finish() {
	if o == nil {
		return
	}
	o.consume()
	attrs := o.root["attributes"].(object)
	attrs["gen_ai.response.status"] = "completed"
	if o.attempt != nil {
		if status, ok := o.attempt["attributes"].(object)["http.response.status_code"]; ok {
			attrs["http.response.status_code"] = status
		}
	}
	reason := o.reason()
	o.failed = reason != ""
	for _, span := range []object{o.attempt, o.root} {
		if span == nil {
			continue
		}
		span["end_ns"] = time.Now().UnixNano()
		span["status"] = "ERROR"
		if o.failed {
			markModelFailure(span, reason)
		} else {
			span["status"] = "OK"
		}
	}
	if o.output != nil && o.ok && !o.failed {
		o.output.Output(o.root["attributes"].(object))
	}
	o.submit(o.rows)
}

func (o *modelObservation) reason() string {
	if o.attempt != nil {
		status, _ := o.attempt["attributes"].(object)["http.response.status_code"].(int)
		if status >= 400 {
			return "model_http"
		}
	}
	if o.failed {
		return "model_stream"
	}
	if o.sse && !o.complete && len(o.finishReasons) == 0 {
		return "model_truncated"
	}
	if !o.ok {
		return "model_transport"
	}
	return ""
}
func markModelFailure(span object, code string) {
	attrs := span["attributes"].(object)
	attrs["error.type"] = code
	attrs["gen_ai.response.status"] = "failed"
	span["status_message"] = code
}
func (o *modelObservation) requestMetadata(body object) {
	attrs := o.root["attributes"].(object)
	attrs["gen_ai.request.stream"] = body["stream"] == true
	for _, key := range []string{"temperature", "top_p", "max_tokens", "max_completion_tokens"} {
		n, ok := body[key].(json.Number)
		if !ok {
			continue
		}
		if strings.HasPrefix(key, "max_") {
			if v, e := n.Int64(); e == nil {
				attrs["gen_ai.request.max_tokens"] = v
			}
		} else if v, e := n.Float64(); e == nil {
			attrs["gen_ai.request."+key] = v
		}
	}
}
