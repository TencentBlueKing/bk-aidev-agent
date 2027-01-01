package telemetry

import (
	"bytes"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
)

func metricSample(kind byte) []byte {
	label := byte(7)
	if kind == 9 {
		label = 9
	}
	point := message{}.timestamp(2, 1).timestamp(3, 2).timestamp(4, 3).field(label, attribute("openclaw.channel", "test")).field(label, attribute("openclaw.chat_id", "private"))
	point = point.field(5, []byte("private"))
	data := message{}.field(1, point)
	metric := message{}.field(1, []byte("openclaw.gateway.rpc.requests")).field(2, []byte("private")).field(kind, data)
	scope := message{}.field(2, metric)
	return message{}.field(1, message{}.field(1, attribute("private", "private")).field(2, scope))
}
func TestNativeMetricFields(t *testing.T) {
	for _, kind := range []byte{5, 7, 9} {
		out, ok := nativeMetrics(metricSample(kind))
		if !ok || !bytes.Contains(out, []byte("openclaw.channel")) || bytes.Contains(out, []byte("private")) || !bytes.Contains(out, []byte("openclaw-gateway")) {
			t.Fatal("unexpected metric fields", kind)
		}
	}
	for _, bad := range [][]byte{{10, 128}, append(metricSample(7), 10, 1)} {
		if _, ok := nativeMetrics(bad); ok {
			t.Fatal("invalid or non-metric payload")
		}
	}
}
func TestNativeMetricCredentialSeparation(t *testing.T) {
	got := make(chan bool, 2)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		got <- r.Header.Get("Authorization") == "collector" && r.URL.Path == "/v1/metrics" && !bytes.Contains(body, []byte("private"))
	}))
	defer server.Close()
	t.Setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", server.URL+"/v1/metrics")
	t.Setenv("OTEL_EXPORTER_OTLP_METRICS_HEADERS", "Authorization=collector")
	r, e := ListenEngine(true)
	if e != nil {
		t.Fatal(e)
	}
	defer r.Close()
	endpoint, auth := r.Settings()
	post := func(key string, data []byte, want int) {
		req, _ := http.NewRequest("POST", endpoint+"/v1/metrics", bytes.NewReader(data))
		req.Header.Set("Authorization", key)
		res, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		res.Body.Close()
		if res.StatusCode != want {
			t.Fatal("status", res.StatusCode)
		}
	}
	post("collector", metricSample(5), 401)
	post(auth, nativeBatch(), 200)
	post(auth, metricSample(7), 200)
	if len(got) != 1 || !<-got {
		t.Fatal("invalid metric delivery")
	}
}

// Decode each wire level separately so a label in a description or a
// resource cannot satisfy an assertion about a data point.
func metricChild(t *testing.T, raw []byte, field uint64) []byte {
	t.Helper()
	var child []byte
	count := 0
	if !fields(raw, func(tag uint64, data []byte, _ uint64) bool {
		if tag == field<<3|2 {
			count++
			child = data
		}
		return true
	}) || count != 1 {
		t.Fatalf("expected one length-delimited field %d, got %d", field, count)
	}
	return child
}
func TestNativeMetricWireLabelsAndTemporality(t *testing.T) {
	for _, kind := range []byte{5, 7, 9} {
		label := byte(7)
		if kind == 9 {
			label = 9
		}
		for _, value := range []any{int64(-7), float64(1.25), "ok"} {
			attr := attribute("openclaw.status", value)
			point := message{}.timestamp(3, 17).field(label, attr).field(label, attribute("openclaw.chat_id", int64(12)))
			if kind != 9 {
				point = point.timestamp(6, 5)
			}
			data := message{16, 2, 24, 1}.field(1, point)
			item := message{}.field(1, []byte("openclaw.count")).field(kind, data)
			out, ok := nativeMetrics(message{}.field(1, message{}.field(2, message{}.field(2, item))))
			if !ok {
				t.Fatal("dropped valid metric")
			}
			resource := metricChild(t, out, 1)
			if !bytes.Equal(metricChild(t, metricChild(t, resource, 1), 1), attribute("service.name", "openclaw-gateway")) {
				t.Fatal("resource identity")
			}
			metric := metricChild(t, metricChild(t, resource, 2), 2)
			if string(metricChild(t, metric, 1)) != "openclaw.count" {
				t.Fatal("wrong name")
			}
			payload := metricChild(t, metric, uint64(kind))
			var temporality, monotonic uint64
			valid := fields(payload, func(tag uint64, _ []byte, v uint64) bool {
				switch tag {
				case 16:
					temporality = v
				case 24:
					monotonic = v
				case 10:
				default:
					return false
				}
				return true
			})
			if !valid || temporality != map[byte]uint64{7: 2, 9: 2}[kind] || monotonic != map[byte]uint64{7: 1}[kind] {
				t.Fatal("invalid metric flags", kind)
			}
			got := metricChild(t, payload, 1)
			if !bytes.Equal(metricChild(t, got, uint64(label)), attr) {
				t.Fatal("lost typed label")
			}
			expected := message{}.timestamp(3, 17).field(label, attr)
			if kind != 9 {
				expected = expected.timestamp(6, 5)
			}
			if !bytes.Equal(got, expected) {
				t.Fatal("point or zero-count histogram changed")
			}
		}
	}
}
