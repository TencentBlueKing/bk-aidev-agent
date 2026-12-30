//go:build grpcinterop

package acp

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

// The paired Python test decodes these requests with the generated OTLP
// messages. Exclusive creation also detects an unexpected replay export.
func TestACPWireInterop(t *testing.T) {
	dir := os.Getenv("TEST_ACP_WIRE_DIR")
	if !filepath.IsAbs(dir) {
		t.Fatal("missing temporary capture directory")
	}
	c, s, j := setup(t)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.Header.Get("Content-Type") != "application/x-protobuf" || (r.URL.Path != "/v1/metrics" && r.URL.Path != "/v1/traces") {
			t.Error("unexpected signal")
			w.WriteHeader(400)
			return
		}
		f, e := os.OpenFile(filepath.Join(dir, filepath.Base(r.URL.Path)+".pb"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if e != nil {
			t.Error("duplicate export")
			w.WriteHeader(409)
			return
		}
		_, e = io.Copy(f, r.Body)
		if f.Close() != nil || e != nil {
			t.Error("capture failed")
		}
	}))
	defer server.Close()
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", server.URL)
	for _, key := range []string{"OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_METRICS_HEADERS", "AIDEV_TRACE_IDENTITY", "AIDEV_EXTRA_OTEL_TARGETS", "AIDEV_OTEL_CAPTURE_CONTENT"} {
		t.Setenv(key, "")
	}
	for i := 0; i < 2; i++ {
		if e := Chat(context.Background(), c, s, j, "run", "thread", "sensitive prompt", 0, io.Discard); e != nil {
			t.Fatal(e)
		}
	}
}
