package platform

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"time"
)

func candidate(status int) bool {
	switch status {
	case 429, 500, 502, 503, 504:
		return true
	}
	return false
}

func retryable(status int, raw []byte) bool {
	if !candidate(status) || len(raw) > 16384 {
		return false
	}
	var payload struct {
		Error object `json:"error"`
	}
	_ = json.Unmarshal(raw, &payload)
	e := payload.Error
	code := fmt.Sprint(e["code"])
	if status == 429 {
		if code == "42903" {
			return true
		}
		if e["type"] == "provider_rate_limited" {
			switch e["reason"] {
			case "queue_full", "queue_busy", "wait_timeout":
				return true
			}
		}
		return false
	}
	return e["type"] != "provider_quota_unavailable" && code != "42901" && code != "42902"
}

func present(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case string:
		return x != ""
	case []any:
		return len(x) > 0
	case object:
		return len(x) > 0
	case json.Number:
		n, err := x.Float64()
		return err == nil && n != 0
	case bool:
		return x
	}
	return true
}

func compatible(body, properties object) bool {
	needsTools := false
	for _, key := range []string{"tools", "functions", "tool_choice", "function_call"} {
		needsTools = needsTools || present(body[key])
	}
	messages, ok := body["messages"].([]any)
	if !ok {
		return false
	}
	for _, raw := range messages {
		msg, ok := raw.(object)
		if !ok {
			return false
		}
		if msg["role"] == "tool" || msg["role"] == "function" || present(msg["tool_calls"]) || present(msg["function_call"]) {
			needsTools = true
		}
		parts, _ := msg["content"].([]any)
		for _, raw := range parts {
			part, ok := raw.(object)
			if !ok {
				return false
			}
			if part["type"] != "text" && (part["type"] != "image_url" || properties["support_vision"] != true) {
				return false
			}
		}
	}
	return !needsTools || properties["support_tools"] == true
}

// Resolve only after a retryable failure. A draft can change its fallback
// without changing generation. Recheck the binding before consulting the catalog.
func (r *modelRoute) resolve(ctx context.Context, client *http.Client, body object) string {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	target := r.fallback
	if r.config.Version == "draft" && r.config.Generation > 0 {
		token, _ := r.token.Load().(string)
		cl := New(r.config, token, r.secret)
		if r.platformTransport != nil {
			cl.http.Transport = r.platformTransport
		} else {
			defer cl.Close()
		}
		data, err := cl.fetchInfo(ctx, false, false)
		if err != nil || data.Model["llm_code"] != r.model {
			return ""
		}
		target, _ = data.Model["fallback_model"].(string)
	}
	if target == r.model || !modelCode.MatchString(target) {
		return ""
	}
	resp, err := r.request(ctx, client, "", nil)
	if err != nil {
		return ""
	}
	defer resp.Body.Close()
	var catalog struct {
		Data []struct {
			ID         string `json:"id"`
			Properties object `json:"property"`
		} `json:"data"`
	}
	if resp.StatusCode/100 != 2 || json.NewDecoder(io.LimitReader(resp.Body, 8<<20)).Decode(&catalog) != nil {
		return ""
	}
	for _, card := range catalog.Data {
		if card.ID == target && compatible(body, card.Properties) {
			return target
		}
	}
	return ""
}
