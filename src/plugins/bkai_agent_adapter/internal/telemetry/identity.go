package telemetry

import (
	"encoding/json"
	"os"
	"strings"
)

// Only these fields from the trusted supervisor may enter telemetry. Decode
// numeric identifiers without first converting them to floating point.
func RuntimeAttributes() map[string]any {
	out := record{}
	raw := os.Getenv("AIDEV_TRACE_IDENTITY")
	if len(raw) == 0 || len(raw) > 16384 || !json.Valid([]byte(raw)) {
		return out
	}
	var data record
	d := json.NewDecoder(strings.NewReader(raw))
	d.UseNumber()
	if d.Decode(&data) != nil {
		return out
	}
	for _, key := range []string{"aidev.agent.code", "aidev.username", "aidev.engine_code", "aidev.engine_version", "aidev.sandbox.id"} {
		v, ok := data[key]
		if !ok && strings.HasPrefix(key, "aidev.engine_") {
			v = data[strings.Replace(key, "_", ".", 1)]
		}
		switch x := v.(type) {
		case string:
			if len(x) <= 512 {
				out[key] = x
			}
		case json.Number:
			if i, e := x.Int64(); e == nil {
				out[key] = i
			}
		}
	}
	return out
}
