// Package telemetry exports the adapter's bounded, per-target turn records.
// Only the parent process reads collector configuration.
package telemetry

import (
	"context"
	"encoding/binary"
	"encoding/hex"
	"math"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strings"
	"time"
)

type record = map[string]any
type Exporter struct {
	grpc     bool
	service  string
	mirror   func([]record, string)
	endpoint string
	headers  http.Header
	client   *http.Client
	queue    chan []record
	done     chan struct{}
	cancel   context.CancelFunc
}

func first(a, b string) string {
	if v := os.Getenv(a); v != "" {
		return v
	}
	return os.Getenv(b)
}

func New() *Exporter {
	endpoint, headers := signalSettings("TRACES")
	if endpoint == "" {
		return nil
	}
	return startExporter(endpoint, headers, &http.Transport{}, "", false, nil)
}
func signalSettings(signal string) (string, http.Header) {
	endpoint := os.Getenv("OTEL_EXPORTER_OTLP_" + signal + "_ENDPOINT")
	if endpoint == "" {
		base := os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
		if base == "" {
			return "", nil
		}
		endpoint = strings.TrimRight(base, "/") + "/v1/" + strings.ToLower(signal)
	}
	u, err := url.Parse(endpoint)
	if err != nil || u.Hostname() == "" || (u.Scheme != "http" && u.Scheme != "https") || u.User != nil || u.Fragment != "" {
		return "", nil
	}
	headers := http.Header{}
	raw := first("OTEL_EXPORTER_OTLP_"+signal+"_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS")
	for _, pair := range strings.Split(raw, ",") {
		if strings.TrimSpace(pair) == "" {
			continue
		}
		key, value, ok := strings.Cut(pair, "=")
		key = http.CanonicalHeaderKey(strings.TrimSpace(key))
		decoded, e := url.PathUnescape(strings.TrimSpace(value))
		if !ok || e != nil || key == "" || strings.ContainsAny(key+decoded, "\r\n\x00") {
			return "", nil
		}
		switch key {
		case "Host", "Content-Length", "Connection", "Transfer-Encoding", "Content-Encoding":
			return "", nil
		}
		headers.Set(key, decoded)
	}
	headers.Set("Content-Type", "application/x-protobuf")
	return endpoint, headers
}
func startExporter(endpoint string, headers http.Header, tr http.RoundTripper, service string, grpc bool, mirror func([]record, string)) *Exporter {
	ctx, cancel := context.WithCancel(context.Background())
	ex := &Exporter{grpc: grpc, service: service, mirror: mirror, endpoint: endpoint, headers: headers, client: &http.Client{Timeout: 2 * time.Second, Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, queue: make(chan []record, 8), done: make(chan struct{}), cancel: cancel}
	go ex.consume(ctx)
	return ex
}

func (e *Exporter) consume(ctx context.Context) {
	defer close(e.done)
	defer e.client.CloseIdleConnections()
	var retry time.Time
	for batch := range e.queue {
		status := "fallback"
		if ctx.Err() == nil && !time.Now().Before(retry) {
			if e.send(ctx, batch) {
				status = "direct_transport_ok"
			} else {
				retry = time.Now().Add(30 * time.Second)
			}
		}
		if e.mirror != nil {
			e.mirror(batch, status)
		}
	}
}

// The owner drains producers before Close. A slow collector never stalls a turn.
func (e *Exporter) Submit(batch []record) {
	if len(batch) == 0 {
		return
	}
	select {
	case e.queue <- batch:
	default:
		if e.mirror != nil {
			e.mirror(batch, "fallback")
		}
	}
}
func (e *Exporter) Close() {
	if e == nil {
		return
	}
	defer e.cancel()
	close(e.queue)
	select {
	case <-e.done:
	case <-time.After(2 * time.Second):
		e.cancel()
		<-e.done
	}
}

// OTLP/HTTP ExportTraceServiceRequest. Only encode the fixed subset produced
// by Turn.Spans. Field numbers match opentelemetry.proto.trace.v1.Span.
type message []byte

func (m message) field(n byte, b []byte) message {
	m = append(m, n<<3|2)
	var buf [10]byte
	size := binary.PutUvarint(buf[:], uint64(len(b)))
	m = append(m, buf[:size]...)
	return append(m, b...)
}
func (m message) timestamp(n byte, v int64) message {
	var buf [8]byte
	binary.LittleEndian.PutUint64(buf[:], uint64(v))
	return append(append(m, n<<3|1), buf[:]...)
}
func attribute(key string, value any) message {
	var v message
	switch x := value.(type) {
	case string:
		v = v.field(1, []byte(x))
	case bool:
		v = message{16, 0}
		if x {
			v[1] = 1
		}
	case float64:
		if math.IsNaN(x) || math.IsInf(x, 0) {
			return nil
		}
		v = v.timestamp(4, int64(math.Float64bits(x)))
	case []string:
		var array message
		for _, item := range x {
			array = array.field(1, message{}.field(1, []byte(item)))
		}
		v = v.field(5, array)
	case int:
		return attribute(key, int64(x))
	case int64:
		var b [10]byte
		size := binary.PutUvarint(b[:], uint64(x))
		v = append(message{3 << 3}, b[:size]...)
	default:
		return nil
	}
	return message{}.field(1, []byte(key)).field(2, v)
}
func identifier(value any, size int) []byte {
	s, _ := value.(string)
	if len(s) != size*2 || strings.Trim(s, "0") == "" {
		return nil
	}
	id, err := hex.DecodeString(s)
	if err != nil {
		return nil
	}
	return id
}

func encode(batch []record) []byte { return encodeService(batch, "") }
func encodeService(batch []record, service string) []byte {
	groups := map[string][]record{}
	var order []string
	for _, row := range batch {
		name := service
		if name == "" {
			attrs, _ := row["attributes"].(record)
			engine, _ := attrs["aidev.engine_code"].(string)
			name = map[string]string{"openclaw": "openclaw-gateway", "hermes": "hermes-agent", "opencode": "opencode", "pi": "pi-agent"}[engine]
			switch row["name"] {
			case "adapter.mcp.discover", "turn.queue", "adapter.model.request", "adapter.model.fallback", "adapter.prepare", "adapter.config.sync", "runner.connect", "agent.info":
				name = ""
			}
			if name == "" {
				name = "aidev-agent-adapter"
			}
		}
		if groups[name] == nil {
			order = append(order, name)
		}
		groups[name] = append(groups[name], row)
	}
	var wire message
	for _, name := range order {
		wire = append(wire, encodeResource(groups[name], name)...)
	}
	return wire
}
func encodeResource(batch []record, service string) []byte {
	resource := message{}.field(1, attribute("service.name", service))
	scope := message{}.field(1, message{}.field(1, []byte("aidev.adapter")))
	count := 0
	for _, r := range batch {
		trace := identifier(r["trace_id"], 16)
		id := identifier(r["span_id"], 8)
		parent := identifier(r["parent_span_id"], 8)
		name, _ := r["name"].(string)
		start, _ := r["start_ns"].(int64)
		end, _ := r["end_ns"].(int64)
		if trace == nil || id == nil || name == "" || start <= 0 || end < start {
			continue
		}
		span := message{}.field(1, trace).field(2, id)
		if state, ok := r["tracestate"].(string); ok && state != "" {
			span = span.field(3, []byte(state))
		}
		if len(parent) > 0 {
			span = span.field(4, parent)
		}
		span = span.field(5, []byte(name))
		kind, status := byte(1), byte(2)
		if r["kind"] == "SERVER" {
			kind = 2
		}
		if r["status"] == "OK" {
			status = 1
		}
		if r["kind"] == "CLIENT" {
			kind = 3
		}
		if r["status"] == "UNSET" {
			status = 0
		}
		span = append(span, 6<<3, kind)
		span = span.timestamp(7, start).timestamp(8, end)
		attrs, _ := r["attributes"].(record)
		keys := make([]string, 0, len(attrs))
		for k := range attrs {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			if kv := attribute(k, attrs[k]); kv != nil {
				span = span.field(9, kv)
			}
		}
		result := message{3 << 3, status}
		if detail, ok := r["status_message"].(string); status == 2 && ok && reasonCode.MatchString(detail) {
			result = result.field(2, []byte(detail))
		}
		span = span.field(15, result)
		scope = scope.field(2, span)
		count++
	}
	if count == 0 {
		return nil
	}
	return message{}.field(1, message{}.field(1, resource).field(2, scope))
}
