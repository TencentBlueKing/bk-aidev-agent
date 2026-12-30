package platform_test

import (
	"bytes"
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"aidev/adapter/internal/acp"
)

func TestPiMetricsWithoutTraceOrReplay(t *testing.T) {
	c, s, j := piSetup(t)
	var n int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&n, 1)
		body, e := io.ReadAll(r.Body)
		if e != nil || r.URL.Path != "/custom" || r.Header.Get("X-Test") != "metric" || !bytes.Contains(body, []byte("aidev_adapter_pi_runs")) || !bytes.Contains(body, []byte("completed")) || bytes.Contains(body, []byte("private")) {
			t.Error("unexpected metric request")
		}
	}))
	defer server.Close()
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-test=trace")
	t.Setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", server.URL+"/custom")
	t.Setenv("OTEL_EXPORTER_OTLP_METRICS_HEADERS", "x-test=metric")
	for i := 0; i < 2; i++ {
		if e := acp.Chat(context.Background(), c, s, j, "private-run", "private-thread", "question", 0, io.Discard); e != nil {
			t.Fatal(e)
		}
	}
	if atomic.LoadInt32(&n) != 1 {
		t.Fatal("missing or duplicate metric export")
	}
}
