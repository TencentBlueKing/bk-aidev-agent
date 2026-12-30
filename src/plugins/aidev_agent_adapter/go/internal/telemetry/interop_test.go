//go:build grpcinterop

package telemetry

import (
	"os"
	"strconv"
	"testing"
	"time"
)

// The paired Python test owns this loopback-only grpcio collector.
func TestGRPCInterop(t *testing.T) {
	port, err := strconv.ParseUint(os.Getenv("TEST_GRPC_PORT"), 10, 16)
	if err != nil || port == 0 {
		t.Fatal("invalid test port")
	}
	target, ok := validateTarget("grpc://127.0.0.1:"+strconv.Itoa(int(port)), "interop", "grpc")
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
	if len(statuses) != 1 || <-statuses != os.Getenv("TEST_GRPC_STATUS") {
		t.Fatal("unexpected collector outcome")
	}
}

func TestMetricWireInterop(t *testing.T) {
	m := &Meter{engine: "hermes", cumulative: cumulativeMetrics(), started: 100, data: map[string]*aggregate{}}
	for i, path := range []string{"TEST_FIRST_METRICS", "TEST_NEXT_METRICS"} {
		m.Record("completed", 250*time.Millisecond)
		if e := os.WriteFile(os.Getenv(path), m.collect(int64(200+i*100)), 0600); e != nil {
			t.Fatal(e)
		}
	}
}
