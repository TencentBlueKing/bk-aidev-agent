package telemetry

import (
	"bytes"
	"encoding/json"
	"strings"
	"unicode/utf8"
)

// Build a detached value. The caller can still pass the original request to
// the model, or commit the original event to the journal after observation.
func cleanValue(v any, depth int) any {
	if depth > 16 {
		return "[redacted]"
	}
	switch x := v.(type) {
	case record:
		if len(x) > 1024 {
			return "[redacted]"
		}
		out := record{}
		for k, value := range x {
			if SafeText(k) != k {
				continue
			}
			switch strings.ToLower(k) {
			case "__aidev_scope":
				continue
			case "data", "image_url", "file_data", "base64", "signed_url", "token", "credentials", "headers", "signature":
				out[k] = "[redacted]"
			default:
				out[k] = cleanValue(value, depth+1)
			}
		}
		return out
	case []any:
		if len(x) > 1024 {
			return "[redacted]"
		}
		out := make([]any, len(x))
		for i, item := range x {
			out[i] = cleanValue(item, depth+1)
		}
		return out
	case string:
		if len(x) > 1<<20 {
			return "[redacted]"
		}
		raw := strings.TrimSpace(x)
		if len(raw) > 1 && (raw[0] == '{' || raw[0] == '[' || raw[0] == '"') && json.Valid([]byte(raw)) {
			var nested any
			dec := json.NewDecoder(strings.NewReader(raw))
			dec.UseNumber()
			if dec.Decode(&nested) == nil {
				b, _ := json.Marshal(cleanValue(nested, depth+1))
				return string(b)
			}
		}
		return SafeText(x)
	case nil, bool, float64, json.Number, int, int64:
		return x
	}
	return "[redacted]"
}

func ToolPayload(value any, limit int) string {
	cleaned := cleanValue(value, 0)
	text, ok := cleaned.(string)
	if !ok {
		raw, err := json.Marshal(cleaned)
		if err != nil {
			return ""
		}
		text = string(raw)
	}
	if len(text) > 2*limit || utf8.RuneCountInString(text) > limit {
		return "[truncated]"
	}
	return text
}

// Preserve complete JSON entries, newest first when the array is too large.
// Never splice raw JSON or cut a credential before sanitizing it.
func Structured(attrs record, key string, entries []any, limit int) {
	var tail [][]byte
	used, chars, original := 2, 2, 2
	truncated := false
	for i := len(entries) - 1; i >= 0; i-- {
		raw, err := json.Marshal(cleanValue(entries[i], 0))
		if err != nil {
			return
		}
		size := utf8.RuneCount(raw)
		original += size
		if i != len(entries)-1 {
			original++
		}
		sep := 0
		if len(tail) > 0 {
			sep = 1
		}
		if truncated || chars+size+sep > limit || used+len(raw)+sep > 2*limit {
			truncated = true
			if i == len(entries)-1 {
				if b := shrinkEntry(raw, limit); b != nil {
					tail = append(tail, b)
				}
			}
			continue
		}
		used += len(raw) + sep
		chars += size + sep
		tail = append(tail, raw)
	}
	for i, j := 0, len(tail)-1; i < j; i, j = i+1, j-1 {
		tail[i], tail[j] = tail[j], tail[i]
	}
	attrs[key] = "[" + string(bytes.Join(tail, []byte(","))) + "]"
	if key == "gen_ai.tool.definitions" {
		return
	}
	prefix := "llm.input"
	if key == "gen_ai.output.messages" {
		prefix = "llm.output"
	}
	attrs[prefix+"_original_length"] = original
	attrs[prefix+"_truncated"] = truncated
}

// Retain the tail of the newest sanitized text, even when it alone
// would exceed the budget. Never split a structured tool argument.
func shrinkEntry(raw []byte, limit int) []byte {
	var item record
	if json.Unmarshal(raw, &item) != nil {
		return nil
	}
	parts, _ := item["parts"].([]any)
	if len(parts) == 0 {
		return nil
	}
	part, ok := parts[len(parts)-1].(record)
	if !ok {
		return nil
	}
	for _, field := range []string{"content", "response"} {
		if value, ok := part[field].(string); ok {
			text := []rune(value)
			if len(text) > limit/6 {
				text = text[len(text)-limit/6:]
			}
			part[field] = string(text)
		}
	}
	item["parts"] = []any{part}
	b, err := json.Marshal(item)
	if err != nil || len(b)+2 > 2*limit || utf8.RuneCount(b)+2 > limit {
		return nil
	}
	return b
}
