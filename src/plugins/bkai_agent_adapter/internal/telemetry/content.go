package telemetry

import (
	"encoding/json"
	"os"
	"regexp"
	"strings"
	"unicode/utf8"
)

func GlobalCapture() bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv("AIDEV_OTEL_CAPTURE_CONTENT"))) {
	case "1", "true", "on", "yes":
		return true
	}
	return false
}

func (g *Group) Capture() bool {
	if GlobalCapture() {
		return true
	}
	if g != nil {
		for _, allowed := range g.capture {
			if allowed {
				return true
			}
		}
	}
	return false
}

// Never mutate shared records: platform, application and Channel exports run
// concurrently and may have distinct policies for the same request.
func FilterContent(rows []record, allowed bool) []record {
	if allowed {
		return rows
	}
	var out []record
	for i, row := range rows {
		attrs, _ := row["attributes"].(record)
		var clean record
		for k := range attrs {
			switch k {
			case "agent.error_message", "agent.session.input", "gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.tool.definitions", "gen_ai.tool.description", "gen_ai.tool.call.arguments", "gen_ai.tool.call.result", "tool.input", "llm.input", "llm.output":
				if clean == nil {
					clean = record{}
					for key, v := range attrs {
						clean[key] = v
					}
				}
				delete(clean, k)
			}
		}
		if clean != nil {
			if out == nil {
				out = append([]record(nil), rows...)
			}
			copyRow := record{}
			for key, v := range row {
				copyRow[key] = v
			}
			copyRow["attributes"] = clean
			out[i] = copyRow
		}
	}
	if out == nil {
		return rows
	}
	return out
}

// Reject the entire text when it contains credential indicators. This also
// protects nested JSON and credentials split across streaming fragments.
var sensitiveText = regexp.MustCompile(`(?i)bearer\s|basic\s|eyJ[A-Za-z0-9_-]+\.|(?:access|refresh|id)[_-]?token|(?:token|signature|sig|credential|key)\s*=|bk_app_secret|api[_-]?key|x-bk-token|authorization|cookie|password|secret|private key|data:[^,]*;base64|\\u[0-9a-f]{4}`)

func SafeText(text string) string {
	if !utf8.ValidString(text) || sensitiveText.MatchString(text) {
		return "[redacted]"
	}
	return text
}

type TextBuffer struct {
	text     strings.Builder
	overflow bool
}

func (b *TextBuffer) Add(delta string) {
	if b.overflow {
		return
	}
	if b.text.Len()+len(delta) > 4*20480 {
		b.overflow = true
		b.text.Reset()
		return
	}
	b.text.WriteString(delta)
}
func (b *TextBuffer) Output(attrs record) {
	if b.overflow {
		attrs["gen_ai.output.messages_truncated"] = true
		return
	}
	Message(attrs, "assistant", b.text.String())
}
func Message(attrs record, role, text string) string {
	if text == "" {
		return ""
	}
	key, limit := "gen_ai.output.messages", 20480
	if role == "user" {
		key, limit = "gen_ai.input.messages", 81920
	}
	text = SafeText(text)
	encode := func(v string) string {
		raw, _ := json.Marshal([]record{{"role": role, "parts": []record{{"type": "text", "content": v}}}})
		return string(raw)
	}
	encoded := encode(text)
	n := utf8.RuneCountInString(encoded)
	attrs[key+"_original_length"] = n
	attrs[key+"_truncated"] = n > limit
	if n > limit || len(encoded) > 2*limit {
		attrs[key+"_truncated"] = true
		// Bound both characters and UTF-8 bytes before the asynchronous queue.
		chars := []rune(text)
		lo, hi := 0, len(chars)
		for lo < hi {
			mid := (lo + hi) / 2
			candidate := encode(string(chars[mid:]))
			if utf8.RuneCountInString(candidate) > limit || len(candidate) > 2*limit {
				lo = mid + 1
			} else {
				hi = mid
			}
		}
		text = string(chars[lo:])
		encoded = encode(text)
	}
	attrs[key] = encoded
	return text
}
