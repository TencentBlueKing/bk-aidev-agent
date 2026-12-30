package telemetry

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/binary"
	"encoding/hex"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

// Decode only the OTLP wire types used by traces. Unknown fields are
// skipped, never forwarded. Traversal depth is fixed by the schema.
func fields(data []byte, visit func(uint64, []byte, uint64) bool) bool {
	for len(data) > 0 {
		tag, n := binary.Uvarint(data)
		if n <= 0 || tag < 8 || tag>>3 > 1<<29-1 {
			return false
		}
		data = data[n:]
		var raw []byte
		var value uint64
		switch tag & 7 {
		case 0:
			value, n = binary.Uvarint(data)
			if n <= 0 {
				return false
			}
			data = data[n:]
		case 1:
			if len(data) < 8 {
				return false
			}
			value = binary.LittleEndian.Uint64(data)
			data = data[8:]
		case 2:
			size, n := binary.Uvarint(data)
			if n <= 0 || size > uint64(len(data)-n) {
				return false
			}
			data = data[n:]
			raw = data[:size]
			data = data[size:]
		case 5:
			if len(data) < 4 {
				return false
			}
			data = data[4:]
		default:
			return false
		}
		if !visit(tag, raw, value) {
			return false
		}
	}
	return true
}

func engineAttribute(raw []byte, attrs record) bool {
	var key string
	var value any
	ok := fields(raw, func(tag uint64, b []byte, _ uint64) bool {
		switch tag {
		case 10:
			key = string(b)
		case 18:
			return fields(b, func(k uint64, text []byte, v uint64) bool {
				switch k {
				case 10:
					if !utf8.Valid(text) {
						return false
					}
					r := []rune(string(text))
					if len(r) > 128 {
						r = r[:128]
					}
					value = string(r)
				case 24:
					value = int(int64(v))
				default:
					value = nil
				}
				return true
			})
		}
		return true
	})
	switch key {
	case "gen_ai.request.model", "gen_ai.tool.name", "openclaw.outcome", "http.response.status_code":
		if value != nil {
			attrs[key] = value
		}
	}
	return ok
}

func engineSpan(data []byte, suppressTools bool) (record, bool) {
	var trace, id, parent []byte
	var name string
	var start, end int64
	var status uint64
	kind := "INTERNAL"
	attrs := record{}
	ok := fields(data, func(tag uint64, b []byte, v uint64) bool {
		switch tag {
		case 10:
			trace = b
		case 18:
			id = b
		case 34:
			parent = b
		case 42:
			name = string(b)
		case 48:
			if v == 3 {
				kind = "CLIENT"
			}
		case 57:
			start = int64(v)
		case 65:
			end = int64(v)
		case 74:
			return engineAttribute(b, attrs)
		case 122:
			return fields(b, func(k uint64, _ []byte, x uint64) bool {
				if k == 24 {
					status = x
				}
				return true
			})
		}
		return true
	})
	if !ok {
		return nil, false
	}
	switch name {
	case "openclaw.tool.execution":
		if suppressTools {
			return nil, true
		}
	case "openclaw.message.processed", "openclaw.harness.run", "openclaw.run", "openclaw.model.call", "openclaw.exec", "openclaw.gateway.rpc.handler", "openclaw.gateway.rpc.response", "openclaw.gateway.rpc.dispatch":
	default:
		return nil, true
	}
	if len(trace) != 16 || len(id) != 8 || len(parent) != 0 && len(parent) != 8 || start <= 0 || end < start || status > 2 {
		return nil, true
	}
	tid, sid := hex.EncodeToString(trace), hex.EncodeToString(id)
	if identifier(tid, 16) == nil || identifier(sid, 8) == nil {
		return nil, true
	}
	attrs["aidev.engine_code"] = "openclaw"
	return record{"trace_id": tid, "span_id": sid, "parent_span_id": hex.EncodeToString(parent), "start_ns": start, "end_ns": end, "name": name, "attributes": attrs, "kind": kind, "status": []string{"UNSET", "OK", "ERROR"}[status]}, true
}
func engineRecords(data []byte, suppress bool) ([]record, bool) {
	var result []record

	ok := fields(data, func(tag uint64, resource []byte, _ uint64) bool {
		if tag != 10 {
			return true
		}
		return fields(resource, func(tag uint64, scope []byte, _ uint64) bool {
			if tag != 18 {
				return true
			}
			return fields(scope, func(tag uint64, span []byte, _ uint64) bool {
				if tag != 18 {
					return true
				}
				if len(result) >= 256 {
					return true
				}
				r, valid := engineSpan(span, suppress)
				if r != nil {
					result = append(result, r)
				}
				return valid
			})
		})
	})
	if !ok {
		return nil, false
	}
	return result, true
}

// Receiver survives gateway reuse. Reset waits for current deliveries before
// the old exporter is drained, then invalidates the generation's trace IDs.
type Receiver struct {
	listener       net.Listener
	metrics        *Exporter
	server         *http.Server
	endpoint, auth string
	suppress       bool
	deliveries     sync.RWMutex
	mu             sync.Mutex
	traces         [256]string
	cursor         int
	generation     uint64
	deliver        func([]record)
}

func ListenEngine(suppress bool) (*Receiver, error) {
	var token [32]byte
	if _, err := rand.Read(token[:]); err != nil {
		return nil, err
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	return ResumeEngine(ln, hex.EncodeToString(token[:]), suppress), nil
}
func ResumeEngine(ln net.Listener, token string, suppress bool) *Receiver {
	r := &Receiver{listener: ln, metrics: newMetricExporter(), endpoint: "http://" + ln.Addr().String(), auth: "Bearer " + token, suppress: suppress}
	r.server = &http.Server{Handler: r, ReadTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 8192}
	go r.server.Serve(ln)
	return r
}
func (r *Receiver) Close() {
	if r != nil {
		r.Reset(nil)
		r.server.Close()
		if r.metrics != nil {
			r.metrics.client.CloseIdleConnections()
		}
	}
}
func (r *Receiver) Reset(deliver func([]record)) {
	if r == nil {
		return
	}
	r.deliveries.Lock()
	defer r.deliveries.Unlock()
	r.mu.Lock()
	defer r.mu.Unlock()
	r.generation++
	r.traces = [256]string{}
	r.cursor = 0
	r.deliver = deliver
}
func (r *Receiver) Own(trace string) {
	if r == nil || trace == "" {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.traces[r.cursor] = trace
	r.cursor = (r.cursor + 1) % len(r.traces)
}
func (r *Receiver) Settings() (string, string) { return r.endpoint, r.auth }
func (r *Receiver) ServeHTTP(w http.ResponseWriter, q *http.Request) {
	metrics := q.URL.RequestURI() == "/v1/metrics" && r.MetricsEnabled()
	if q.Method != "POST" || (!metrics && q.URL.RequestURI() != "/v1/traces") {
		w.WriteHeader(404)
		return
	}
	if subtle.ConstantTimeCompare([]byte(q.Header.Get("Authorization")), []byte(r.auth)) != 1 {
		w.WriteHeader(401)
		return
	}
	r.mu.Lock()
	g := r.generation
	r.mu.Unlock()
	data, err := io.ReadAll(io.LimitReader(q.Body, (1<<20)+1))
	if err != nil {
		w.WriteHeader(400)
		return
	}
	if len(data) > 1<<20 {
		w.WriteHeader(413)
		return
	}
	if metrics {
		payload, valid := nativeMetrics(data)
		if !valid {
			w.WriteHeader(400)
			return
		}
		if len(payload) > 0 && !r.metrics.sendPayload(q.Context(), payload) {
			w.WriteHeader(502)
			return
		}
		w.Header().Set("Content-Type", "application/x-protobuf")
		return
	}
	batch, ok := engineRecords(data, r.suppress)
	if !ok {
		w.WriteHeader(400)
		return
	}
	r.deliveries.RLock()
	defer r.deliveries.RUnlock()
	r.mu.Lock()
	deliver, traces, current := r.deliver, r.traces, r.generation
	r.mu.Unlock()
	if deliver != nil && g == current {
		accepted := batch[:0]
		for _, span := range batch {
			for _, id := range traces {
				if span["trace_id"] == id {
					accepted = append(accepted, span)
					break
				}
			}
		}
		if len(accepted) > 0 {
			deliver(accepted)
		}
	}
	w.Header().Set("Content-Type", "application/x-protobuf")
}

func (r *Receiver) GatewayListener() (net.Listener, string) {
	if r == nil {
		return nil, ""
	}
	return r.listener, strings.TrimPrefix(r.auth, "Bearer ")
}
