package telemetry

import (
	"math"
	"net/http"
	"regexp"
	"time"
)

// A metrics destination is configured only by the Adapter process. The
// engine receives a local capability, never upstream URLs or headers.
func newMetricExporter() *Exporter {
	endpoint, headers := signalSettings("METRICS")
	if endpoint == "" {
		return nil
	}
	return &Exporter{endpoint: endpoint, headers: headers, client: &http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
}
func (r *Receiver) MetricsEnabled() bool { return r != nil && r.metrics != nil }

var metricName = regexp.MustCompile(`^openclaw\.[a-zA-Z0-9_.-]{1,120}$`)
var metricUnit = regexp.MustCompile(`^[a-zA-Z0-9%{}./_-]{1,32}$`)

// Rebuild only Gauge, Sum and Histogram. Resource metadata, descriptions,
// exemplars and unrecognized attributes can contain user or machine data.
func nativeMetrics(data []byte) ([]byte, bool) {
	scope := message{}.field(1, message{}.field(1, []byte("openclaw")))
	count := 0
	ok := fields(data, func(tag uint64, resource []byte, _ uint64) bool {
		if tag != 10 {
			return true
		}
		return fields(resource, func(tag uint64, raw []byte, _ uint64) bool {
			if tag != 18 {
				return true
			}
			return fields(raw, func(tag uint64, item []byte, _ uint64) bool {
				if tag != 18 {
					return true
				}
				metric, valid := nativeMetric(item)
				if !valid {
					return false
				}
				if metric != nil {
					count++
					if count > 512 {
						return false
					}
					scope = scope.field(2, metric)
				}
				return true
			})
		})
	})
	if !ok || count == 0 {
		return nil, ok
	}
	resource := message{}.field(1, attribute("service.name", "openclaw-gateway"))
	return message{}.field(1, message{}.field(1, resource).field(2, scope)), true
}
func nativeMetric(data []byte) (message, bool) {
	var name, unit, raw []byte
	var kind byte
	ok := fields(data, func(tag uint64, b []byte, _ uint64) bool {
		switch tag {
		case 10:
			name = b
		case 26:
			unit = b
		case 42, 58, 74:
			kind = byte(tag >> 3)
			raw = b
		}
		return true
	})
	if !ok || kind == 0 || !metricName.Match(name) {
		return nil, ok
	}
	out := message{}.field(1, name)
	if metricUnit.Match(unit) {
		out = out.field(3, unit)
	}
	var points message
	seen := false
	ok = fields(raw, func(tag uint64, b []byte, v uint64) bool {
		switch tag {
		case 10:
			point, valid := nativePoint(b, kind == 9)
			if !valid {
				return false
			}
			if len(point) > 0 {
				points = points.field(1, point)
				seen = true
			}
		case 16, 24:
			if kind == 5 || tag == 24 && kind != 7 {
				return true
			}
			if v > 2 || tag == 24 && v > 1 {
				return false
			}
			points = append(points, byte(tag), byte(v))
		}
		return true
	})
	if !ok || !seen {
		return nil, ok
	}
	return out.field(kind, points), true
}
func nativePoint(data []byte, hist bool) (message, bool) {
	var point message
	var timestamp bool
	value := hist
	ok := fields(data, func(tag uint64, b []byte, v uint64) bool {
		switch {
		case tag == 17 || tag == 25:
			if tag == 25 {
				timestamp = v != 0
			}
			point = point.timestamp(byte(tag>>3), int64(v))
		case !hist && (tag == 33 || tag == 49), hist && (tag == 33 || tag == 41 || tag == 89 || tag == 97):
			if tag == 33 || !hist {
				value = true
			}
			point = point.timestamp(byte(tag>>3), int64(v))
		case hist && (tag == 50 || tag == 58):
			if len(b)%8 != 0 {
				return false
			}
			point = point.field(byte(tag>>3), b)
		case hist && tag == 74, !hist && tag == 58:
			var key string
			var val any
			if !fields(b, func(k uint64, raw []byte, _ uint64) bool {
				if k == 10 {
					key = string(raw)
				}
				if k == 18 {
					return fields(raw, func(a uint64, text []byte, num uint64) bool {
						val = nil
						switch a {
						case 10:
							if metricUnit.Match(text) {
								val = string(text)
							}
						case 24:
							val = int64(num)
						case 33:
							val = math.Float64frombits(num)
						}
						return true
					})
				}
				return true
			}) {
				return false
			}
			switch key {
			case "openclaw.outcome", "openclaw.channel", "openclaw.method", "openclaw.gateway.rpc.method", "openclaw.provider", "openclaw.kind", "openclaw.status":
				if encoded := attribute(key, val); len(encoded) > 0 {
					point = point.field(byte(tag>>3), encoded)
				}
			}
		}
		return true
	})
	if !ok || !timestamp || !value {
		return nil, ok
	}
	return point, true
}
