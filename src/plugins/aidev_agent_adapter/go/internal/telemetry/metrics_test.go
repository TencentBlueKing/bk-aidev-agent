package telemetry

import (
	"bytes"
	"crypto/sha256"
	"fmt"
	"testing"
	"time"
)

func TestPiMetricWireMatchesPython(t *testing.T) {
	m := &Meter{started: 100, data: map[string]*aggregate{}}
	m.Record("completed", 250*time.Millisecond)
	m.Record("completed", time.Second)
	// Python ExportMetricsServiceRequest for two delta points, one outcome.
	digest := fmt.Sprintf("%x", sha256.Sum256(m.collect(200)))
	if digest != "988fbb43a40e43eef08bfa9d520b9e57f0fd9dc7ba9ad860b6435455adb0d2ee" {
		t.Fatal("different protobuf")
	}
	if len(m.collect(300)) != 0 {
		t.Fatal("repeated delta")
	}
	m.Record("sensitive", time.Millisecond)
	payload := m.collect(400)
	if bytes.Contains(payload, []byte("sensitive")) || !bytes.Contains(payload, []byte("error")) {
		t.Fatal("unbounded labels")
	}
}

func TestMetricSettingsSeparateFromTraces(t *testing.T) {
	cleanTargets(t)
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "https://unused.invalid/traces")
	t.Setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "")
	if NewMeter() != nil {
		t.Fatal("trace endpoint reused for metrics")
	}
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost/base/")
	endpoint, _ := signalSettings("METRICS")
	if endpoint != "http://localhost/base/v1/metrics" {
		t.Fatal("wrong path")
	}
}
