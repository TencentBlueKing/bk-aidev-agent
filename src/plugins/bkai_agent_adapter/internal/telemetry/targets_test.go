package telemetry

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

func encodedTargets(s string) string { return base64.StdEncoding.EncodeToString([]byte(s)) }
func cleanTargets(t *testing.T) {
	for _, key := range []string{"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS", "BKAI_AGENT_OTEL_EXPORTER_TYPE", "AIDEV_EXTRA_OTEL_TARGETS"} {
		t.Setenv(key, "")
	}
}
func TestTargetParsing(t *testing.T) {
	cleanTargets(t)
	raw := encodedTargets(`{"otel_url":"collector:443","otel_token":"private","targets":[{"url":"grpcs://collector:443","token":"private"},{"endpoint":"https://another/base","token":"other","protocol":"http"}]}`)
	a := PlatformTargets(raw)
	if len(a) != 2 || !a[0].grpc || a[1].endpoint != "https://another/base/v1/traces" || strings.Contains(fmt.Sprintf("%#v", a), "private") {
		t.Fatal("target identity or redaction")
	}
	for _, bad := range []string{raw + "\n", "%", strings.Repeat("a", 16385), encodedTargets(`{"url":"http://collector/not-a-service","token":"x","protocol":"grpc"}`)} {
		if len(PlatformTargets(bad)) != 0 {
			t.Fatal("invalid input")
		}
	}
	for _, url := range []string{"http://169.254.169.254", "https://[::]", "https://a@b", "http://host:0", "http://host?x", "http://host#x", "http://host:65536"} {
		if _, ok := validateTarget(url, "test", "http"); ok {
			t.Fatal("invalid endpoint")
		}
	}
	if _, ok := validateTarget("https://host", "a\nb", "http"); ok {
		t.Fatal("unsafe header")
	}
	var rows []string
	for i := 0; i < 10; i++ {
		rows = append(rows, fmt.Sprintf(`{"url":"collector%d","token":"test"}`, i))
	}
	if len(PlatformTargets(encodedTargets("["+strings.Join(rows, ",")+"]"))) != 8 {
		t.Fatal("target cap")
	}
}
func TestTargetFanout(t *testing.T) {
	cleanTargets(t)
	var primary, extra int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		switch r.URL.Path {
		case "/v1/traces":
			atomic.AddInt32(&primary, 1)
			if r.Header.Get("X-Bk-Token") != "one" || !bytes.Equal(body, encode(fixture())) {
				t.Error("primary isolation")
			}
		case "/other/v1/traces":
			atomic.AddInt32(&extra, 1)
			if r.Header.Get("X-Bk-Token") != "two" || !bytes.Equal(body, encodeService(fixture(), "app")) {
				t.Error("extra isolation")
			}
		default:
			t.Error("unexpected route")
		}
	}))
	defer srv.Close()
	t.Setenv("AIDEV_EXTRA_OTEL_TARGETS", fmt.Sprintf(`[{"endpoint":"%s/v1/traces","token":"one","protocol":"http"},{"endpoint":"%s/other","token":"two","protocol":"http"}]`, srv.URL, srv.URL))
	if NewGroup(nil, "app", false, nil) != nil {
		t.Fatal("caller target enabled outside runner")
	}
	target, _ := validateTarget(srv.URL, "one", "http")
	var mirrors int32
	g := NewGroup([]Target{target, target}, "app", true, func(b []record, status string) {
		atomic.AddInt32(&mirrors, 1)
		if status != "direct_transport_ok" || b[0]["span_id"] != fixture()[0]["span_id"] {
			t.Error("wrong mirror")
		}
	})
	if g.Submit(fixture()) {
		t.Error("duplicate relay")
	}
	g.Close()
	if atomic.LoadInt32(&primary) != 1 || atomic.LoadInt32(&extra) != 1 || atomic.LoadInt32(&mirrors) != 1 {
		t.Fatal("incorrect fanout")
	}
}
func TestTargetRejectionAndCooldown(t *testing.T) {
	cleanTargets(t)
	var n int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { atomic.AddInt32(&n, 1); w.Write([]byte{10, 2, 8, 1}) }))
	defer srv.Close()
	target, _ := validateTarget(srv.URL, "one", "http")
	statuses := make(chan string, 2)
	g := NewGroup([]Target{target}, "", true, func(_ []record, status string) { statuses <- status })
	g.Submit(fixture())
	g.Submit(fixture())
	g.Close()
	if atomic.LoadInt32(&n) != 1 || len(statuses) != 2 || <-statuses != "fallback" || <-statuses != "fallback" {
		t.Fatal("partial rejection")
	}
}
func TestTargetGrpc(t *testing.T) {
	srv := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		if r.ProtoMajor != 2 || r.URL.Path != "/opentelemetry.proto.collector.trace.v1.TraceService/Export" || r.Header.Get("Content-Type") != "application/grpc" || r.Header.Get("X-Bk-Token") != "one" || len(body) < 5 || body[0] != 0 || int(binary.BigEndian.Uint32(body[1:])) != len(body)-5 || !bytes.Equal(body[5:], encode(fixture())) {
			t.Error("invalid gRPC request")
		}
		w.Header().Set("Trailer", "Grpc-Status")
		w.Header().Set("Content-Type", "application/grpc")
		w.Write([]byte{0, 0, 0, 0, 0})
		w.Header().Set("Grpc-Status", "0")
	}))
	srv.EnableHTTP2 = true
	srv.StartTLS()
	defer srv.Close()
	target, _ := validateTarget(srv.URL, "one", "grpc")
	result := make(chan string, 1)
	ex := target.start("", func(_ []record, status string) { result <- status })
	ex.client.Transport.(*http.Transport).TLSClientConfig.RootCAs = srv.Client().Transport.(*http.Transport).TLSClientConfig.RootCAs
	ex.Submit(fixture())
	ex.Close()
	if len(result) != 1 || <-result != "direct_transport_ok" {
		t.Fatal("grpc failed")
	}
}
func TestExplicitTargetDeduplicated(t *testing.T) {
	cleanTargets(t)
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector")
	t.Setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-bk-token=one")
	target, _ := validateTarget("https://collector", "one", "http")
	g := NewGroup([]Target{target}, "", true, nil)
	defer g.Close()
	if !g.Direct() || len(g.targets) != 0 {
		t.Fatal("duplicate explicit target")
	}
}

func TestCollectorWarningsAndInvalidResponses(t *testing.T) {
	for _, body := range [][]byte{nil, {10, 0}, {10, 3, 18, 1, 'w'}, {10, 5, 8, 0, 18, 1, 'w'}} {
		if !accepted(body) {
			t.Fatal("zero rejections triggered fallback")
		}
	}
	for _, body := range [][]byte{{10}, {10, 2, 8, 1}, {10, 3, 18, 2, 'w'}, {10, 2, 8, 128}, {10, 3, 18, 1, 255}, {10, 0, 10, 0}} {
		if accepted(body) {
			t.Fatal("invalid or rejected batch accepted")
		}
	}
}

func TestTargetRejectsMalformedPreferredFields(t *testing.T) {
	cleanTargets(t)
	for _, raw := range []string{
		`[{"otel_url":true,"url":"http://other","token":"test"}]`,
		`[{"otel_token":123,"token":"test","url":"http://other"}]`,
		`[{"protocol":["grpc"],"url":"http://other","token":"test"}]`,
	} {
		if len(PlatformTargets(encodedTargets(raw))) != 0 {
			t.Fatal("malformed platform target accepted")
		}
	}
	if len(parseTargets(`[{"endpoint":{},"url":"grpc://other","token":"test"},{"protocol":true,"url":"http://other","token":"test"}]`, false)) != 0 {
		t.Fatal("malformed runner target accepted")
	}
}

func TestCollectorUnknownFieldsAndRejections(t *testing.T) {
	if !accepted([]byte{16, 1, 10, 2, 24, 1}) || accepted([]byte{16, 1, 10, 2, 8, 1}) || accepted([]byte{16, 128}) {
		t.Fatal("proto extensions")
	}
}

func TestServingParentOnlyProjectsApplicationRoots(t *testing.T) {
	const trace = "11111111111111111111111111111111"
	const relay = "2222222222222222"
	const client = "3333333333333333"
	row := func(name, parent, run string) record {
		return record{"trace_id": trace, "span_id": "4444444444444444", "name": name, "parent_span_id": parent, "attributes": record{"aidev.run.id": run}}
	}
	original := []record{row("agent.execution", relay, "a"), row("invoke_agent", "4444444444444444", "a"), row("turn.queue", relay, "a"), row("turn.queue", relay, "b"), row("agent.execution", "5555555555555555", "a")}
	platform, extra := &Exporter{queue: make(chan []record, 1)}, &Exporter{queue: make(chan []record, 1)}
	g := &Group{platformCount: 1, targets: []*Exporter{platform, extra}}
	if !g.SubmitTurn(original, "00-"+trace+"-"+client+"-01") {
		t.Fatal("missing channel mirror")
	}
	base, app := <-platform.queue, <-extra.queue
	for i, want := range []string{client, "4444444444444444", client, relay, "5555555555555555"} {
		if app[i]["parent_span_id"] != want || base[i]["parent_span_id"] != original[i]["parent_span_id"] {
			t.Fatal("projection", i)
		}
	}
	if original[0]["parent_span_id"] != relay || original[2]["parent_span_id"] != relay {
		t.Fatal("mutated relay")
	}
	for _, carrier := range []string{"bad", "00-" + trace + "-0000000000000000-01", "00-" + trace + "-4444444444444444-01", "00-" + strings.Repeat("9", 32) + "-" + client + "-01"} {
		if applicationBatch(original, carrier)[0]["parent_span_id"] != relay {
			t.Fatal("invalid serving parent")
		}
	}
}

func TestRuntimeIdentityAllowList(t *testing.T) {
	t.Setenv("AIDEV_TRACE_IDENTITY", `{"aidev.engine.version":"legacy","aidev.engine_version":"current","aidev.engine.code":"pi","aidev.sandbox.id":9007199254740993,"aidev.username":false,"credential":"not-for-export"}`)
	attrs := RuntimeAttributes()
	if len(attrs) != 3 || attrs["aidev.engine_version"] != "current" || attrs["aidev.engine_code"] != "pi" || attrs["aidev.sandbox.id"] != int64(9007199254740993) {
		t.Fatal("invalid identity projection")
	}
}

func TestCollectorDialRejectsResolvedLocalMetadata(t *testing.T) {
	target := Target{token: "for-test", endpoint: "https://example.test"}
	if fmt.Sprintf("%v %#v", target, &target) != "OTLP target OTLP target" {
		t.Fatal("target formatting includes confidential settings")
	}
	for _, host := range []string{"0.0.0.0", "169.254.169.254", "224.0.0.1", "::", "fe80::1", "ff02::1", "::ffff:169.254.0.1"} {
		lookup := func(_ context.Context, name string) ([]net.IPAddr, error) {
			if name != "collector.test" {
				t.Fatal("unexpected hostname")
			}
			return []net.IPAddr{{IP: net.ParseIP("192.0.2.5")}, {IP: net.ParseIP(host)}}, nil
		}
		conn, err := dialResolvedCollector(context.Background(), "tcp", "collector.test:4317", lookup, func(context.Context, string, string) (net.Conn, error) {
			t.Fatal("dial preceded validation of all DNS answers")
			return nil, io.EOF
		})
		if conn != nil {
			conn.Close()
			t.Fatal("unexpected connection")
		}
		if err == nil || err.Error() != "invalid collector address" {
			t.Fatal("unsafe collector not rejected before dialing", host)
		}
	}
}

func TestCollectorDialPinsResolvedAddresses(t *testing.T) {
	lookups, dials := 0, 0
	lookup := func(context.Context, string) ([]net.IPAddr, error) {
		lookups++
		return []net.IPAddr{{IP: net.ParseIP("192.0.2.5")}, {IP: net.ParseIP("2001:db8::1")}}, nil
	}
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	conn, e := dialResolvedCollector(context.Background(), "tcp", "collector.test:4317", lookup, func(_ context.Context, network, address string) (net.Conn, error) {
		dials++
		if network != "tcp" {
			t.Fatal("transport changed")
		}
		if dials == 1 && address == "192.0.2.5:4317" {
			return nil, io.EOF
		}
		if dials != 2 || address != "[2001:db8::1]:4317" {
			t.Fatal("unverified destination")
		}
		return a, nil
	})
	if e != nil || conn != a || lookups != 1 || dials != 2 {
		t.Fatal("not pinned to one resolution")
	}
}
