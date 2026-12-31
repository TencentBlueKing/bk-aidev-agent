package telemetry

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"unicode/utf8"

	"golang.org/x/net/http2"
)

// Target is never serialized into a snapshot or forwarded to an engine.
func (t Target) identity() Target { t.capture = false; return t }

type Target struct {
	capture         bool
	endpoint, token string
	grpc            bool
}

func (Target) String() string   { return "OTLP target" }
func (Target) GoString() string { return "OTLP target" }

func parseTargets(raw string, platform bool) []Target {
	if raw == "" || len(raw) > 16384 {
		return nil
	}
	data := []byte(raw)
	if platform {
		if strings.ContainsAny(raw, "\r\n") {
			return nil
		}
		decoded, err := base64.StdEncoding.Strict().DecodeString(raw)
		if err != nil {
			return nil
		}
		data = decoded
	}
	var doc any
	if json.Unmarshal(data, &doc) != nil {
		return nil
	}
	items, _ := doc.([]any)
	if root, ok := doc.(record); ok && platform {
		nested, _ := root["targets"].([]any)
		items = append([]any{root}, nested...)
	}
	var result []Target
	seen := map[Target]bool{}
	for _, item := range items {
		row, _ := item.(record)
		// A malformed preferred field must not silently select another
		// destination or enable the default plaintext-capable protocol.
		valid := true
		value := func(keys ...string) string {
			for _, key := range keys {
				if row[key] == nil {
					continue
				}
				v, ok := row[key].(string)
				if !ok {
					valid = false
					return ""
				}
				if v != "" {
					return v
				}
			}
			return ""
		}
		var endpoint, token string
		protocol := value("protocol", "exporter_type")
		if platform {
			endpoint, token = value("otel_url", "endpoint", "url"), value("otel_token", "token")
			if protocol == "" {
				protocol = os.Getenv("BKAI_AGENT_OTEL_EXPORTER_TYPE")
			}
		} else {
			endpoint, token = value("endpoint", "url"), value("token")
		}
		if !valid {
			continue
		}
		if protocol == "" {
			protocol = "grpc"
		}
		target, ok := validateTarget(strings.TrimSpace(endpoint), token, strings.ToLower(strings.TrimSpace(protocol)))
		if ok && !seen[target] {
			seen[target] = true
			target.capture = row["capture_content"] == true
			result = append(result, target)
			if len(result) == 8 {
				break
			}
		}
	}
	return result
}
func PlatformTargets(raw string) []Target { return parseTargets(raw, true) }
func blocked(ip net.IP) bool {
	return ip.IsUnspecified() || ip.IsLinkLocalUnicast() || ip.IsMulticast()
}
func validateTarget(endpoint, token, protocol string) (Target, bool) {
	var empty Target
	if endpoint == "" || len(endpoint) > 512 || token == "" || len(token) > 512 || strings.TrimSpace(token) != token || strings.ContainsAny(endpoint, " ?#\\") {
		return empty, false
	}
	for _, r := range endpoint + token {
		if r < 32 || r > 126 {
			return empty, false
		}
	}
	if protocol == "grpc" && !strings.Contains(endpoint, "://") {
		endpoint = "https://" + endpoint
	}
	u, err := url.Parse(endpoint)
	if err != nil || u.Hostname() == "" || u.User != nil || strings.HasSuffix(u.Host, ":") || strings.Contains(u.Host, "%") {
		return empty, false
	}
	if strings.Contains(u.Hostname(), ":") && (!strings.HasPrefix(u.Host, "[") || net.ParseIP(u.Hostname()) == nil) {
		return empty, false
	}
	if port := u.Port(); port != "" {
		n, e := strconv.Atoi(port)
		if e != nil || n < 1 || n > 65535 {
			return empty, false
		}
	}
	if ip := net.ParseIP(u.Hostname()); ip != nil && blocked(ip) {
		return empty, false
	}
	switch protocol {
	case "grpc":
		// Only the explicitly insecure schemes select prior-knowledge h2c.
		// A bare authority, grpcs or https never falls back to cleartext.
		if u.Path != "" && u.Path != "/" || u.RawPath != "" {
			return empty, false
		}
		switch u.Scheme {
		case "http", "grpc":
			u.Scheme = "http"
		case "https", "grpcs":
			u.Scheme = "https"
		default:
			return empty, false
		}
		u.Path = "/opentelemetry.proto.collector.trace.v1.TraceService/Export"
	case "http":
		if u.Scheme != "http" && u.Scheme != "https" {
			return empty, false
		}
		u.Path = strings.TrimRight(u.Path, "/")
		if !strings.HasSuffix(u.Path, "/v1/traces") {
			u.Path += "/v1/traces"
		}
	default:
		return empty, false
	}
	return Target{endpoint: u.String(), token: token, grpc: protocol == "grpc"}, true
}

// Validate every resolved address, then dial the selected IP without a
// second DNS lookup. TLS still uses the original collector hostname.
func dialCollector(ctx context.Context, network, address string) (net.Conn, error) {
	return dialResolvedCollector(ctx, network, address, net.DefaultResolver.LookupIPAddr, (&net.Dialer{}).DialContext)
}

func dialResolvedCollector(ctx context.Context, network, address string, lookup func(context.Context, string) ([]net.IPAddr, error), dial func(context.Context, string, string) (net.Conn, error)) (net.Conn, error) {
	host, port, err := net.SplitHostPort(address)
	if err != nil {
		return nil, err
	}
	ips, err := lookup(ctx, host)
	if err != nil {
		return nil, err
	}
	for _, ip := range ips {
		if blocked(ip.IP) {
			return nil, errors.New("invalid collector address")
		}
	}
	for _, ip := range ips {
		conn, e := dial(ctx, network, net.JoinHostPort(ip.IP.String(), port))
		if e == nil {
			return conn, nil
		}
	}
	return nil, errors.New("collector unavailable")
}

func (t Target) start(service string, mirror func([]record, string)) *Exporter {
	tr := &http.Transport{DialContext: dialCollector, ForceAttemptHTTP2: true}
	headers := http.Header{}
	headers.Set("X-Bk-Token", t.token)
	headers.Set("Content-Type", "application/x-protobuf")
	if t.grpc {
		headers.Set("Content-Type", "application/grpc")
		headers.Set("Te", "trailers")
		if strings.HasPrefix(t.endpoint, "http://") {
			// A distinct pool per target prevents credential sharing. Do not
			// negotiate an HTTP/1 upgrade or consult ambient proxy variables.
			clear := &http2.Transport{AllowHTTP: true, DisableCompression: true, MaxHeaderListSize: 64 << 10,
				DialTLSContext: func(ctx context.Context, network, addr string, _ *tls.Config) (net.Conn, error) {
					return dialCollector(ctx, network, addr)
				}}
			return startExporter(t.endpoint, headers, clear, service, true, mirror)
		}
		tr.DisableCompression = true
		tr.TLSClientConfig = &tls.Config{MinVersion: tls.VersionTLS12, VerifyConnection: func(cs tls.ConnectionState) error {
			if cs.NegotiatedProtocol != "h2" {
				return errors.New("missing HTTP/2")
			}
			return nil
		}}

	}
	return startExporter(t.endpoint, headers, tr, service, t.grpc, mirror)
}

func (e *Exporter) send(ctx context.Context, batch []record) bool {
	return e.sendPayload(ctx, encodeService(batch, e.service))
}
func (e *Exporter) sendPayload(ctx context.Context, payload []byte) bool {
	if e.grpc {
		header := make([]byte, 5)
		binary.BigEndian.PutUint32(header[1:], uint32(len(payload)))
		payload = append(header, payload...)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, e.endpoint, bytes.NewReader(payload))
	if err != nil {
		return false
	}
	// Do not replay an export after a stream error or redirect.
	req.GetBody = nil
	req.Header = e.headers.Clone()
	resp, err := e.client.Do(req)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	if resp.StatusCode/100 != 2 {
		return false
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 65537))
	if err != nil || len(body) > 65536 {
		return false
	}
	if e.grpc {
		media := strings.ToLower(strings.TrimSpace(strings.SplitN(resp.Header.Get("Content-Type"), ";", 2)[0]))
		if resp.StatusCode != http.StatusOK || (media != "application/grpc" && media != "application/grpc+proto") || resp.ProtoMajor != 2 || len(resp.Trailer.Values("Grpc-Status")) != 1 || resp.Trailer.Get("Grpc-Status") != "0" || len(body) < 5 || body[0] != 0 || int(binary.BigEndian.Uint32(body[1:])) != len(body)-5 {
			return false
		}
		body = body[5:]
	}
	// Empty ExportTraceServiceResponse means success. Never retry a partial
	// rejection, and never log a collector-supplied diagnostic.
	return accepted(body)
}

// Decode the two fields of ExportTracePartialSuccess. A collector may
// include a warning with zero rejected spans. Do not expose its text.
func accepted(body []byte) bool {
	seen := false
	return fields(body, func(tag uint64, raw []byte, _ uint64) bool {
		if tag>>3 != 1 {
			return true
		}
		if tag != 10 || seen {
			return false
		}
		seen = true
		return fields(raw, func(field uint64, data []byte, n uint64) bool {
			switch field >> 3 {
			case 1:
				return field == 8 && n == 0
			case 2:
				return field == 18 && utf8.Valid(data)
			}
			return true
		})
	})
}

type Group struct {
	capture       []bool
	platformCount int
	direct        *Exporter
	targets       []*Exporter
	primary       *Exporter
}

func NewGroup(platform []Target, app string, runner bool, mirror func([]record, string)) *Group {
	g := &Group{direct: New()}
	if mirror != nil {
		relay := mirror
		mirror = func(rows []record, status string) { relay(FilterContent(rows, GlobalCapture()), status) }
	}
	seen := map[Target]bool{}
	if g.direct != nil {
		seen[Target{endpoint: strings.TrimRight(g.direct.endpoint, "/"), token: g.direct.headers.Get("X-Bk-Token")}] = true
		mirror = nil
	}
	for _, t := range platform {
		if seen[t.identity()] {
			continue
		}
		seen[t.identity()] = true
		ex := t.start("", mirror)
		if mirror != nil {
			g.primary = ex
			mirror = nil
		}
		g.capture = append(g.capture, t.capture)
		g.targets = append(g.targets, ex)
	}
	g.platformCount = len(g.targets)
	if runner {
		for _, t := range parseTargets(os.Getenv("AIDEV_EXTRA_OTEL_TARGETS"), false) {
			if !seen[t.identity()] {
				g.capture = append(g.capture, t.capture)
				g.targets = append(g.targets, t.start(app, nil))
				seen[t.identity()] = true
			}
		}
	}
	if g.direct == nil && len(g.targets) == 0 {
		return nil
	}
	return g
}
func (g *Group) Direct() bool { return g != nil && g.direct != nil }

// Return true when the caller should queue a Channel copy itself.
func (g *Group) Submit(batch []record) bool { return g.SubmitTurn(batch, "") }

// Platform exports and relay copies keep their original parent. Only
// additional application targets may skip the relay in the same trace.
func applicationBatch(batch []record, parent string) []record {
	parts := startupParent.FindStringSubmatch(parent)
	if len(batch) == 0 || parts == nil || strings.Trim(parts[2], "0") == "" || batch[0]["name"] != "agent.execution" || batch[0]["trace_id"] != parts[1] {
		return batch
	}
	relay, _ := batch[0]["parent_span_id"].(string)
	if relay == "" || relay == parts[2] {
		return batch
	}
	attrs, _ := batch[0]["attributes"].(record)
	run, _ := attrs["aidev.run.id"].(string)
	if run == "" {
		return batch
	}
	out := append([]record(nil), batch...)
	for i, row := range batch {
		a, _ := row["attributes"].(record)
		if (row["name"] == "agent.execution" || row["name"] == "turn.queue") && row["parent_span_id"] == relay && row["trace_id"] == parts[1] && a["aidev.run.id"] == run && row["span_id"] != parts[2] {
			copyRow := record{}
			for k, v := range row {
				copyRow[k] = v
			}
			copyRow["parent_span_id"] = parts[2]
			out[i] = copyRow
		}
	}
	return out
}
func (g *Group) SubmitTurn(batch []record, parent string) bool {
	if g == nil {
		return true
	}
	if g.direct != nil {
		g.direct.Submit(FilterContent(batch, GlobalCapture()))
	}
	for i, ex := range g.targets {
		if i == g.platformCount && parent != "" {
			batch = applicationBatch(batch, parent)
		}
		ex.Submit(FilterContent(batch, i < len(g.capture) && g.capture[i]))
	}
	return g.direct == nil && g.primary == nil
}
func (g *Group) Close() {
	if g == nil {
		return
	}
	var wg sync.WaitGroup
	for _, ex := range append(g.targets, g.direct) {
		wg.Add(1)
		go func(e *Exporter) { defer wg.Done(); e.Close() }(ex)
	}
	wg.Wait()
}
