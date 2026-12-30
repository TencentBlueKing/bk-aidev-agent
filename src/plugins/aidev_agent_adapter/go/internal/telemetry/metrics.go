package telemetry

import (
	"context"
	"encoding/binary"
	"math"
	"os"
	"strings"

	"sync"
	"time"
)

// Aggregate completed turns independently of trace sampling.
// No run IDs, session IDs or free-form error messages become metric labels.
var bounds = []float64{0, .005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 120, 300}

type aggregate struct {
	count   int64
	seconds float64
	buckets []int64
}
type Meter struct {
	cumulative bool
	engine     string
	mu         sync.Mutex
	started    int64
	data       map[string]*aggregate
	stop, done chan struct{}
	cancel     context.CancelFunc
}

func cumulativeMetrics() bool {
	switch strings.ToUpper(strings.TrimSpace(os.Getenv("OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE"))) {
	case "DELTA", "LOWMEMORY":
		return false
	default:
		return true
	}
}

func NewMeter() *Meter { return EngineMeter("pi") }
func EngineMeter(engine string) *Meter {
	e := newMetricExporter()
	if e == nil {
		return nil
	}
	ctx, cancel := context.WithCancel(context.Background())
	m := &Meter{cumulative: cumulativeMetrics(), engine: engine, started: time.Now().UnixNano(), data: map[string]*aggregate{}, stop: make(chan struct{}), done: make(chan struct{}), cancel: cancel}
	go func() {
		defer close(m.done)
		defer e.client.CloseIdleConnections()
		tick := time.NewTicker(5 * time.Second)
		defer tick.Stop()
		for {
			last := false
			select {
			case <-m.stop:
				last = true
			case <-tick.C:
			}
			if payload := m.collect(time.Now().UnixNano()); len(payload) > 0 {
				e.sendPayload(ctx, payload)
			}
			if last {
				return
			}
		}
	}()
	return m
}
func (m *Meter) Record(outcome string, d time.Duration) {
	switch outcome {
	case "unrecoverable", "completed", "timeout", "cancelled":
	default:
		outcome = "error"
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	a := m.data[outcome]
	if a == nil {
		a = &aggregate{buckets: make([]int64, len(bounds)+1)}
		m.data[outcome] = a
	}
	a.count++
	a.seconds += d.Seconds()
	idx := 0
	for idx < len(bounds) && d.Seconds() > bounds[idx] {
		idx++
	}
	a.buckets[idx]++
}
func (m *Meter) Close() {
	if m == nil {
		return
	}
	defer m.cancel()
	close(m.stop)
	select {
	case <-m.done:
	case <-time.After(2 * time.Second):
		m.cancel()
		<-m.done
	}
}
func packed(values []int64) []byte {
	out := make([]byte, 8*len(values))
	for i, v := range values {
		binary.LittleEndian.PutUint64(out[i*8:], uint64(v))
	}
	return out
}
func (m *Meter) collect(end int64) []byte {
	m.mu.Lock()
	start, data := m.started, m.data
	temporality := byte(1)
	if m.cumulative {
		// Snapshot the mutable buckets before releasing the writer lock.
		temporality = 2
		data = make(map[string]*aggregate, len(m.data))
		for k, a := range m.data {
			copyPoint := *a
			copyPoint.buckets = append([]int64(nil), a.buckets...)
			data[k] = &copyPoint
		}
	} else {
		m.started = end
		m.data = map[string]*aggregate{}
	}
	m.mu.Unlock()
	if len(data) == 0 {
		return nil
	}
	// Counter and histogram have the same temporality in all SDK modes.
	var sum, hist message
	limits := make([]int64, len(bounds))
	for i, v := range bounds {
		limits[i] = int64(math.Float64bits(v))
	}
	engine := m.engine
	if engine == "" {
		engine = "pi"
	}
	prefix := "aidev_adapter_acp_"
	if engine == "pi" {
		prefix = "aidev_adapter_pi_"
	}
	identity := RuntimeAttributes()
	delete(identity, "aidev.engine_code")
	for outcome, a := range data {
		labels := func(point message, field byte) message {
			for k, v := range identity {
				point = point.field(field, attribute(k, v))
			}
			return point.field(field, attribute("aidev.engine_code", engine)).field(field, attribute("outcome", outcome))
		}
		times := message{}.timestamp(2, start).timestamp(3, end)
		sum = sum.field(1, labels(times.timestamp(6, a.count), 7))
		histogram := times.timestamp(4, a.count).timestamp(5, int64(math.Float64bits(a.seconds))).field(6, packed(a.buckets)).field(7, packed(limits))
		hist = hist.field(1, labels(histogram, 9))
	}
	sum = append(sum, 16, temporality, 24, 1)
	hist = append(hist, 16, temporality)
	scope := message{}.field(1, message{}.field(1, []byte("aidev.adapter")))
	scope = scope.field(2, message{}.field(1, []byte(prefix+"runs")).field(3, []byte("1")).field(7, sum))
	scope = scope.field(2, message{}.field(1, []byte(prefix+"run_duration")).field(3, []byte("s")).field(9, hist))
	resource := message{}.field(1, attribute("service.name", "aidev-agent-adapter"))
	return message{}.field(1, message{}.field(1, resource).field(2, scope))
}
