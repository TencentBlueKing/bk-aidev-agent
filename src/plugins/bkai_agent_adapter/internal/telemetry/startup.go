package telemetry

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"
)

// Startup belongs to one registration generation, never a chat turn.
// Only the connection loop advances it; retries share the same deadline.
type Startup struct {
	discovery                               *DiscoveryTracker
	progress                                *progress
	started                                 time.Time
	stage, reason                           string
	trace, parent, prepare, syncID, connect string
	state                                   string
	engine, mode                            string
	generation                              int64
	spans                                   []record
	direct, finished                        bool
}

var startupParent = regexp.MustCompile("^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

func spanID(n int) string {
	var b [16]byte
	if _, err := rand.Read(b[:n]); err != nil {
		return ""
	}
	return hex.EncodeToString(b[:n])
}
func NewGeneration(parent, state, engine, mode string, generation int64) *Startup {
	endpoint, _ := signalSettings("TRACES")
	s := &Startup{engine: engine, mode: mode, generation: generation, direct: endpoint != ""}
	if parent == "" {
		s.trace = spanID(16)
	} else if parts := startupParent.FindStringSubmatch(parent); parts != nil && strings.Trim(parts[1], "0") != "" && strings.Trim(parts[2], "0") != "" && strings.Contains("13579bdf", parts[3][1:]) {
		s.trace, s.parent = parts[1], parts[2]
		if len(state) <= 512 && strings.IndexFunc(state, func(r rune) bool { return r < 32 || r > 126 }) < 0 {
			s.state = state
		}
	}
	return s
}
func BeginStartup(endpoint, app, tenant, ticket, engine string, generation int64) *Startup {
	mode := "startup"
	if os.Getenv("AIDEV_RELOAD_PROOF") != "" {
		mode = "reload"
	}
	s := NewGeneration(os.Getenv("AIDEV_STARTUP_TRACEPARENT"), os.Getenv("AIDEV_STARTUP_TRACESTATE"), engine, mode, generation)
	s.progress = newProgress(endpoint, app, tenant, ticket)
	s.advance("adapter.init")
	return s
}
func (s *Startup) emit(outcome string) {
	if s.progress == nil || s.stage == "" {
		return
	}
	detail := ""
	if outcome == "failed" {
		detail = s.failureReason()
	}
	event := record{"stage": s.stage, "outcome": outcome, "elapsed_ms": time.Since(s.started).Round(time.Millisecond).Milliseconds(), "detail": detail}
	if !s.direct && s.trace != "" {
		event["relay"] = true
	}
	s.progress.send(event)
}
func (s *Startup) advance(stage string) {
	s.emit("ok")
	s.stage = stage
	s.started = time.Now()
	s.emit("started")
}
func (s *Startup) Sync() {
	if s == nil || s.finished || s.syncID != "" {
		return
	}
	s.advance("adapter.config.sync")
	s.prepare, s.syncID = spanID(8), spanID(8)
	s.discovery = &DiscoveryTracker{parent: "00-" + s.trace + "-" + s.prepare + "-01", state: s.state}
}
func (s *Startup) span(name, id, parent string, ok bool, attrs record) {
	if s.trace == "" || id == "" {
		return
	}
	status, detail := "OK", ""
	if !ok {
		status = "ERROR"
		detail = s.failureReason()
		attrs["aidev.reason"] = detail
	}
	s.spans = append(s.spans, record{"name": name, "kind": "INTERNAL", "trace_id": s.trace, "span_id": id, "parent_span_id": parent, "start_ns": s.started.UnixNano(), "end_ns": time.Now().UnixNano(), "status": status, "attributes": attrs, "status_message": detail})
}
func (s *Startup) prepared(ok bool) {
	s.closeDiscovery(ok)
	s.span("adapter.config.sync", s.syncID, s.prepare, ok, record{"aidev.engine_code": s.engine})
	s.span("adapter.prepare", s.prepare, s.parent, ok, record{"aidev.engine_code": s.engine, "aidev.config.mode": s.mode, "aidev.config.generation": int(s.generation)})
}
func (s *Startup) Connect() {
	if s == nil || s.finished || s.stage != "adapter.config.sync" {
		return
	}
	s.prepared(true)
	s.advance("runner.connect")
	s.connect = spanID(8)
}
func (s *Startup) Inject(reg record) {
	if s == nil || s.finished || s.trace == "" || s.connect == "" {
		return
	}
	reg["traceparent"] = "00-" + s.trace + "-" + s.connect + "-01"
	if s.state != "" {
		reg["tracestate"] = s.state
	}
}
func (s *Startup) Finish(ok bool, submit func([]record)) {
	if s == nil || s.finished {
		return
	}
	s.finished = true
	switch s.stage {
	case "adapter.config.sync":
		s.prepared(ok)
	case "runner.connect":
		s.span("runner.connect", s.connect, s.prepare, ok, record{})
		if len(s.spans) >= 2 {
			parent := s.spans[len(s.spans)-2]
			if parent["span_id"] == s.prepare {
				parent["end_ns"] = s.spans[len(s.spans)-1]["end_ns"]
				if !ok {
					parent["status"] = "ERROR"
					parent["status_message"] = s.failureReason()
					parent["attributes"].(record)["aidev.reason"] = s.failureReason()
				}
			}
		}
	}
	if ok {
		s.emit("ok")
	} else {
		s.emit("failed")
	}
	if len(s.spans) > 0 {
		if s.progress != nil && !s.direct {
			s.progress.send(record{"spans": s.spans})
		} else if submit != nil {
			submit(s.spans)
		} else if s.direct {
			if exporter := New(); exporter != nil {
				exporter.Submit(s.spans)
				exporter.Close()
			}
		}
	}
	s.progress.close()
}
func (s *Startup) Wait() {
	if s != nil && s.progress != nil && s.finished {
		<-s.progress.done
	}
}

type startupKey struct{}
type agentInfoKey struct{}
type infoCarrier struct {
	parent, state string
	attrs         record
}

func (s *Startup) Context(ctx context.Context) context.Context {
	if s == nil || s.finished {
		return ctx
	}
	return context.WithValue(ctx, startupKey{}, s)
}

// Keep the startup carrier scoped to the authenticated agent.info request.
// Skill downloads and third-party tools must not inherit it.
func AgentInfo(ctx context.Context, fetch func(context.Context) error) error {
	s, _ := ctx.Value(startupKey{}).(*Startup)
	if s == nil || s.trace == "" || s.finished || s.stage != "adapter.config.sync" {
		return fetch(ctx)
	}
	id := spanID(8)
	started := time.Now().UnixNano()
	attrs := record{"aidev.engine_code": s.engine, "http.request.method": "GET"}
	err := fetch(context.WithValue(ctx, agentInfoKey{}, infoCarrier{"00-" + s.trace + "-" + id + "-01", s.state, attrs}))
	if id != "" {
		s.span("agent.info", id, s.syncID, err == nil, attrs)
		item := s.spans[len(s.spans)-1]
		item["kind"] = "CLIENT"
		item["start_ns"] = started
	}
	return err
}
func InjectAgentInfo(req *http.Request) {
	if carrier, ok := req.Context().Value(agentInfoKey{}).(infoCarrier); ok {
		req.Header.Set("Traceparent", carrier.parent)
		if carrier.state != "" {
			req.Header.Set("Tracestate", carrier.state)
		}
	}
}

// FinishReload keeps the failed generation out of the restored platform's
// exporters. Only a process-wide exporter or the negotiated Channel may see it.
func (s *Startup) FinishReload() []record {
	if s == nil || s.direct {
		s.Finish(false, nil)
		return nil
	}
	var pending []record
	s.Finish(false, func(rows []record) { pending = rows })
	return pending
}
