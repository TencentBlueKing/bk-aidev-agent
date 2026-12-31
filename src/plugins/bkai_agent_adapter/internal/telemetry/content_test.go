package telemetry

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"unicode/utf8"
)

func TestContentIsolationOnWireAndMirror(t *testing.T) {
	cleanTargets(t)
	t.Setenv("AIDEV_OTEL_CAPTURE_CONTENT", "")
	var calls, mirrors int32
	rows := fixture()
	attrs := rows[0]["attributes"].(record)
	attrs["gen_ai.input.messages"] = "only-opted-in"
	attrs["agent.session.input"] = "only-opted-in"
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		switch r.URL.Path {
		case "/v1/traces":
			if !bytes.Equal(body, encode(rows)) {
				t.Error("primary lost content")
			}
		case "/extra/v1/traces":
			if !bytes.Equal(body, encodeService(fixture(), "app")) {
				t.Error("extra saw content")
			}
		default:
			t.Error("unexpected route")
		}
		atomic.AddInt32(&calls, 1)
	}))
	defer srv.Close()
	targets := PlatformTargets(encodedTargets(fmt.Sprintf(`{"url":"%s","token":"one","protocol":"http","capture_content":true}`, srv.URL)))
	t.Setenv("AIDEV_EXTRA_OTEL_TARGETS", fmt.Sprintf(`[{"endpoint":"%s","token":"one","protocol":"http"},{"endpoint":"%s/extra","token":"two","protocol":"http","capture_content":"true"}]`, srv.URL, srv.URL))
	g := NewGroup(targets, "app", true, func(b []record, status string) {
		if !bytes.Equal(encode(b), encode(fixture())) {
			t.Error("mirror exposed content")
		}
		atomic.AddInt32(&mirrors, 1)
	})
	if !g.Capture() || len(g.targets) != 2 {
		t.Fatal("capture or deduplication")
	}
	g.Submit(rows)
	g.Close()
	if atomic.LoadInt32(&calls) != 2 || atomic.LoadInt32(&mirrors) != 1 || attrs["agent.session.input"] != "only-opted-in" {
		t.Fatal("target fanout mutated input")
	}
}

func TestDuplicateCaptureCannotEscalate(t *testing.T) {
	cleanTargets(t)
	t.Setenv("AIDEV_OTEL_CAPTURE_CONTENT", "")
	raw := encodedTargets(`[{"url":"collector","token":"a"},{"url":"collector","token":"a","capture_content":true}]`)
	targets := PlatformTargets(raw)
	t.Setenv("AIDEV_EXTRA_OTEL_TARGETS", `[{"endpoint":"collector","token":"a","capture_content":true}]`)
	g := NewGroup(targets, "app", true, nil)
	if g == nil || g.Capture() || len(g.targets) != 1 {
		t.Fatal("duplicate escalated capture")
	}
	g.Close()
}
func TestMessageLimitsAndRedaction(t *testing.T) {
	attrs := record{}
	for _, text := range []string{"authorization: Bearer private", `{"nested":"{\\"api_key\\":\\"private\\"}"}`, "-----BEGIN RSA PRIVATE KEY-----", "data:image/png;base64,private", `\u0061ccess_token=private`} {
		if Message(attrs, "user", text) != "[redacted]" {
			t.Fatal("unfiltered content")
		}
	}
	Message(attrs, "assistant", strings.Repeat("长", 30000)+"end")
	encoded := attrs["gen_ai.output.messages"].(string)
	if !json.Valid([]byte(encoded)) || !strings.Contains(encoded, "end") || !utf8.ValidString(encoded) || len(encoded) > 40960 || attrs["gen_ai.output.messages_truncated"] != true {
		t.Fatal("invalid bounded message")
	}
	var output TextBuffer
	output.Add(strings.Repeat("x", 81920))
	output.Add("tail")
	row := record{}
	output.Output(row)
	if row["gen_ai.output.messages"] != nil || row["gen_ai.output.messages_truncated"] != true {
		t.Fatal("overflow retained")
	}
}
