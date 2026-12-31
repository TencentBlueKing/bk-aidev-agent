package telemetry

import (
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func fixture() []record {
	return []record{{"trace_id": strings.Repeat("11", 16), "span_id": strings.Repeat("22", 8), "parent_span_id": strings.Repeat("33", 8), "name": "tool.execution", "start_ns": int64(123), "end_ns": int64(456), "kind": "SERVER", "status": "OK", "attributes": record{"tool.call_index": 254}}}
}

func TestOTLPWireMatchesPython(t *testing.T) {
	// Generated using opentelemetry.proto.collector.trace.v1.trace_service_pb2.
	const golden = "0aa4010a270a250a0c736572766963652e6e616d6512150a1361696465762d6167656e742d6164617074657212790a0f0a0d61696465762e6164617074657212660a101111111111111111111111111111111112082222222222222222220833333333333333332a0e746f6f6c2e657865637574696f6e3002397b0000000000000041c8010000000000004a160a0f746f6f6c2e63616c6c5f696e646578120318fe017a021801"
	if hex.EncodeToString(encode(fixture())) != golden {
		t.Fatal("invalid wire format")
	}
}

func TestOTLPExplicitEndpointAndNoRedirect(t *testing.T) {
	target := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { t.Error("collector credential redirected") }))
	defer target.Close()
	called := make(chan bool, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		called <- r.URL.Path == "/custom" && r.Header.Get("X-Bk-Token") == "local+value=" && r.Header.Get("Content-Type") == "application/x-protobuf"
		http.Redirect(w, r, target.URL, http.StatusTemporaryRedirect)
	}))
	defer server.Close()
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", target.URL)
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", server.URL+"/custom")
	t.Setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-bk-token=wrong")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-bk-token=local+value%3D")
	ex := New()
	ex.Submit(fixture())
	ex.Close()
	select {
	case ok := <-called:
		if !ok {
			t.Fatal("unexpected headers or path")
		}
	default:
		t.Fatal("not exported")
	}
}

func TestOTLPBoundedAndMalformedSettings(t *testing.T) {
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-auth=invalid%0Aheader")
	if New() != nil {
		t.Fatal("invalid header")
	}
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-test=safe")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "file:///local")
	if New() != nil {
		t.Fatal("file endpoint")
	}
	ex := &Exporter{queue: make(chan []record, 1)}
	done := make(chan struct{})
	go func() { ex.Submit(fixture()); ex.Submit(fixture()); close(done) }()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("blocked producer")
	}
}

func TestMalformedSpanCannotBreakBatch(t *testing.T) {
	batch := append([]record{nil, {"trace_id": "invalid"}}, fixture()...)
	if string(encode(batch)) != string(encode(fixture())) {
		t.Fatal("invalid record escaped")
	}
}

func TestMixedServicesAndDiscoveryReason(t *testing.T) {
	names := []string{"adapter.prepare", "adapter.mcp.discover", "turn.queue", "adapter.model.request", "adapter.model.fallback", "openclaw.model.call"}
	var rows []record
	for _, name := range names {
		r := fixture()[0]
		r["name"] = name
		r["attributes"] = record{"aidev.engine_code": "openclaw"}
		r["status"] = "ERROR"
		r["status_message"] = "arbitrary upstream text"
		if name == "adapter.mcp.discover" {
			r["status_message"] = "mcp_discover_rejected"
		}
		rows = append(rows, r)
	}
	rows = append(rows, record{"attributes": record{"aidev.engine_code": "pi"}})
	for _, override := range []string{"", "custom"} {
		seen := map[string]int{}
		if !fields(encodeService(rows, override), func(k uint64, v []byte, _ uint64) bool {
			if k != 10 {
				return false
			}
			service := string(metricChild(t, metricChild(t, metricChild(t, metricChild(t, v, 1), 1), 2), 1))
			count := 0
			ok := fields(metricChild(t, v, 2), func(tag uint64, span []byte, _ uint64) bool {
				if tag != 18 {
					return true
				}
				count++
				name := string(metricChild(t, span, 5))
				seen[name]++
				want := override
				if want == "" {
					want = "aidev-agent-adapter"
					if name == "openclaw.model.call" {
						want = "openclaw-gateway"
					}
				}
				if service != want {
					t.Errorf("%s exported to %s", name, service)
				}
				detail := ""
				if !fields(metricChild(t, span, 15), func(tag uint64, b []byte, _ uint64) bool {
					if tag == 18 {
						detail = string(b)
					}
					return true
				}) {
					return false
				}
				if name == "adapter.mcp.discover" && detail != "mcp_discover_rejected" || name != "adapter.mcp.discover" && detail != "" {
					t.Error("wrong status", name)
				}
				return true
			})
			return ok && count > 0
		}) {
			t.Fatal("invalid or empty resource group")
		}
		for _, name := range names {
			if seen[name] != 1 {
				t.Fatal("wrong span count", name)
			}
		}
	}
}

type stalledCollector struct{ started chan struct{} }

func (s stalledCollector) RoundTrip(req *http.Request) (*http.Response, error) {
	close(s.started)
	<-req.Context().Done()
	return nil, req.Context().Err()
}
func TestCloseDrainsFallback(t *testing.T) {
	started := make(chan struct{})
	var statuses []string
	ex := startExporter("http://127.0.0.1/v1/traces", http.Header{}, stalledCollector{started}, "", false, func(batch []record, state string) { statuses = append(statuses, state) })
	ex.Submit(fixture())
	select {
	case <-started:
	case <-time.After(time.Second):
		ex.Close()
		t.Fatal("not exporting")
	}
	ex.Submit(fixture())
	ex.Submit(fixture())
	ex.Close()
	if strings.Join(statuses, ",") != "fallback,fallback,fallback" {
		t.Fatal(statuses)
	}
}
