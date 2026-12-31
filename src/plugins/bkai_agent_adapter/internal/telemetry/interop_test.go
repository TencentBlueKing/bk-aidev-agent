package telemetry

import (
	"bytes"
	"golang.org/x/net/http2"
	"golang.org/x/net/http2/h2c"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"

	"testing"
	"time"
)

func TestGRPCInterop(t *testing.T) {
	server := httptest.NewServer(h2c.NewHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data, e := io.ReadAll(r.Body)
		if e != nil || r.ProtoMajor != 2 || !bytes.Contains(data, []byte("vendor=ok")) || !bytes.Contains(data, []byte("length")) {
			t.Error("missing trace fields")
		}
		w.Header().Set("Trailer", "Grpc-Status")
		w.Header().Set("Content-Type", "application/grpc")
		w.Write([]byte{0, 0, 0, 0, 0})
		w.Header().Set("Grpc-Status", "0")
	}), &http2.Server{}))
	defer server.Close()
	target, ok := validateTarget("grpc"+strings.TrimPrefix(server.URL, "http"), "interop", "grpc")
	if !ok {
		t.Fatal("invalid target")
	}
	statuses := make(chan string, 1)
	ex := target.start("", func(rows []record, status string) { statuses <- status })
	rows := fixture()
	rows[0]["tracestate"] = "vendor=ok"
	rows[0]["attributes"] = record{"flag": true, "large": int64(1<<54 + 1), "temperature": 0.125, "reasons": []string{"stop", "length"}}
	ex.Submit(rows)
	ex.Close()
	if len(statuses) != 1 || <-statuses != "direct_transport_ok" {
		t.Fatal("unexpected collector outcome")
	}
}

func TestMetricWireInterop(t *testing.T) {
	m := &Meter{engine: "hermes", cumulative: cumulativeMetrics(), started: 100, data: map[string]*aggregate{}}
	var previous []byte
	for i := 0; i < 2; i++ {
		m.Record("completed", 250*time.Millisecond)
		data := m.collect(int64(200 + i*100))
		if bytes.Equal(data, previous) || !bytes.Contains(data, []byte("hermes")) {
			t.Fatal("missing metric update")
		}
		previous = data
	}
}
