package telemetry

import (
	"net/http"
	"regexp"
	"strings"
	"sync"
	"time"
)

// A tracker is created once per registration. Handlers retain only this
// mailbox, never the connection loop's mutable Startup or its exporters.
type DiscoveryTracker struct {
	mu                    sync.Mutex
	parent, state, reason string
	rows                  []record
	closed                bool
}

func (s *Startup) Discovery() *DiscoveryTracker {
	if s == nil {
		return nil
	}
	return s.discovery
}
func (s *Startup) closeDiscovery(ok bool) {
	d := s.discovery
	if d == nil {
		return
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	d.closed = true
	if !ok && s.reason == "" {
		s.reason = d.reason
	}
	s.spans = append(s.spans, d.rows...)
	d.rows = nil
	d.reason = ""
}

type Discovery struct {
	row, attrs    record
	parent, state string
	submit        func([]record)
	tracker       *DiscoveryTracker
}

func (d *DiscoveryTracker) Begin(engine, path, parent string, submit func([]record)) *Discovery {
	var tracker *DiscoveryTracker
	state := ""
	if parent == "" {
		if d == nil {
			return nil
		}
		d.mu.Lock()
		closed := d.closed
		d.mu.Unlock()
		if closed {
			return nil
		}
		tracker, parent, state, submit = d, d.parent, d.state, nil
	} else if submit == nil {
		return nil
	}
	attrs := RuntimeAttributes()
	attrs["http.request.method"] = "POST"
	attrs["url.path"] = path
	attrs["aidev.engine_code"] = engine
	a := &Discovery{attrs: attrs, tracker: tracker, submit: submit, state: state}
	parts := startupParent.FindStringSubmatch(parent)
	if parts != nil && strings.Trim(parts[1], "0") != "" && strings.Trim(parts[2], "0") != "" && strings.Contains("13579bdf", parts[3][1:]) {
		if id := spanID(8); id != "" {
			a.parent = "00-" + parts[1] + "-" + id + "-01"
			a.row = record{"name": "adapter.mcp.discover", "kind": "CLIENT", "trace_id": parts[1], "span_id": id, "parent_span_id": parts[2], "attributes": attrs, "start_ns": time.Now().UnixNano()}
		}
	}
	return a
}
func (a *Discovery) Inject(req *http.Request) {
	if a != nil && a.parent != "" {
		req.Header.Set("Traceparent", a.parent)
		if a.state != "" {
			req.Header.Set("Tracestate", a.state)
		}
	}
}

var apiCode = regexp.MustCompile(`^([1-9][0-9]{0,11}|INVALID_ARGUMENT|INVALID_REQUEST|OUT_OF_RANGE|FAILED_PRECONDITION|UNAUTHENTICATED|IAM_NO_PERMISSION|NO_PERMISSION|NOT_FOUND|ABORTED|REQUEST_TIMEOUT|RATELIMIT_EXCEED|RESOURCE_EXHAUSTED|INTERNAL|UNKNOWN)$`)

func (a *Discovery) Response(status int, h http.Header, code string, rejected bool) {
	if a == nil {
		return
	}
	if status >= 100 && status <= 599 {
		a.attrs["http.response.status_code"] = status
	}
	id := h.Get("X-Bkapi-Request-Id")
	if id == "" {
		id = h.Get("X-Request-Id")
	}
	if requestID.MatchString(id) {
		a.attrs["bk.apigw.request_id"] = id
	}
	if !rejected {
		return
	}
	if apiCode.MatchString(code) {
		a.attrs["aidev.api.error_code"] = code
	} else {
		code = ""
	}
	reason := "rejected"
	switch {
	case status == 404 || status == 405 || code == "NOT_FOUND" || strings.HasPrefix(code, "16404"):
		reason = "route_not_found"
	case status == 401 || status == 403 || code == "UNAUTHENTICATED" || code == "IAM_NO_PERMISSION" || code == "NO_PERMISSION" || strings.HasPrefix(code, "16401") || strings.HasPrefix(code, "16403"):
		reason = "auth_failed"
	case status == 504 || code == "REQUEST_TIMEOUT":
		reason = "timeout"
	case status >= 500 || code == "INTERNAL" || code == "UNKNOWN" || code == "RATELIMIT_EXCEED" || code == "RESOURCE_EXHAUSTED":
		reason = "unavailable"
	}
	a.attrs["aidev.reason"] = "mcp_discover_" + reason
}
func (a *Discovery) Transport(timeout bool) {
	if a == nil {
		return
	}
	reason := "mcp_discover_unavailable"
	if timeout {
		reason = "mcp_discover_timeout"
	}
	a.attrs["aidev.reason"] = reason
}
func (a *Discovery) Finish(ok bool) {
	if a == nil {
		return
	}
	reason, status := "", "OK"
	if !ok {
		status = "ERROR"
		reason, _ = a.attrs["aidev.reason"].(string)
		if reason == "" {
			reason = "mcp_discover_invalid_response"
			a.attrs["aidev.reason"] = reason
		}
	}
	if a.row != nil {
		a.row["status"], a.row["status_message"], a.row["end_ns"] = status, reason, time.Now().UnixNano()
	}
	if d := a.tracker; d != nil {
		d.mu.Lock()
		defer d.mu.Unlock()
		if !d.closed {
			d.reason = reason
			if len(d.rows) < 32 && a.row != nil {
				d.rows = append(d.rows, a.row)
			}
		}
	} else if a.row != nil {
		a.submit([]record{a.row})
	}
}
