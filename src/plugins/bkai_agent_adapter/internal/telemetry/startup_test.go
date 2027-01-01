package telemetry

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const parentSample = "00-11111111111111111111111111111111-2222222222222222-01"

func TestProgressOrigin(t *testing.T) {
	for _, row := range []struct {
		url, runner, platform string
		ok                    bool
	}{
		{"https://a:443/p", "wss://A/run", "", true},
		{"https://a/p", "wss://b", "https://A:443", true},
		{"http://[::1]/p", "ws://[::1]:80/run", "", true},
		{"http://a", "wss://a", "http://a", false},
		{"http://a:81", "ws://a", "", false},
		{"https://a", "ws://a", "", false},
		{"https://other", "wss://a", "https://b", false},
	} {
		if trustedProgress(row.url, row.runner, row.platform) != row.ok {
			t.Fatal(row.url)
		}
	}
	for _, bad := range []string{"http://a#", "http://a?x", "http://user@a", "http://a:0", "http://a:", "http://a:65536", "http://a/a b", "http://a\\b"} {
		if trustedProgress(bad, "ws://a", "") {
			t.Fatal("invalid origin")
		}
	}
}
func TestProgressStagesAndTrace(t *testing.T) {
	cleanTargets(t)
	events := make(chan record, 12)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var event, auth record
		if r.Method != "POST" || r.Header.Get("X-Startup-Ticket") != "ticket" || json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &auth) != nil || auth["bk_app_secret"] != nil || auth["access_token"] != "local" || json.NewDecoder(r.Body).Decode(&event) != nil {
			t.Error("invalid event headers")
		}
		events <- event
	}))
	defer srv.Close()
	t.Setenv("CHANNEL_RUNNER_URL", "ws"+strings.TrimPrefix(srv.URL, "http")+"/runner")
	t.Setenv("AIDEV_STARTUP_PROGRESS_URL", srv.URL+"/progress")
	t.Setenv("AIDEV_STARTUP_PROGRESS_TICKET", "")
	t.Setenv("AIDEV_ACCESS_TOKEN", "local")
	t.Setenv("AIDEV_APP_SECRET", "private")
	t.Setenv("AIDEV_STARTUP_TRACEPARENT", parentSample)
	t.Setenv("AIDEV_STARTUP_TRACESTATE", "tenant=local")
	s := BeginStartup("https://unused.invalid", "app", "tenant", "ticket", "pi", 7)
	s.Sync()
	err := AgentInfo(s.Context(context.Background()), func(ctx context.Context) error {
		req, _ := http.NewRequestWithContext(ctx, "GET", "https://unused.invalid", nil)
		InjectAgentInfo(req)
		if !strings.HasPrefix(req.Header.Get("Traceparent"), parentSample[:36]) || req.Header.Get("Tracestate") != "tenant=local" {
			t.Error("agent.info parent")
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	s.Connect()
	s.Connect()
	reg := record{}
	s.Inject(reg)
	s.Finish(true, func([]record) { t.Error("duplicated progress spans") })
	s.Finish(false, nil)
	s.Wait()
	if len(events) != 7 {
		t.Fatal("unexpected event count", len(events))
	}
	for _, stage := range []string{"adapter.init", "adapter.config.sync", "runner.connect"} {
		for _, outcome := range []string{"started", "ok"} {
			v := <-events
			if v["stage"] != stage || v["outcome"] != outcome || v["relay"] != true || v["detail"] != "" {
				t.Fatal("stage order")
			}
		}
	}
	batch := (<-events)["spans"].([]any)
	if len(batch) != 4 {
		t.Fatal("span count")
	}
	info, sync, prepare, connect := batch[0].(record), batch[1].(record), batch[2].(record), batch[3].(record)
	if info["parent_span_id"] != sync["span_id"] || sync["parent_span_id"] != prepare["span_id"] || prepare["parent_span_id"] != strings.Repeat("2", 16) || connect["parent_span_id"] != prepare["span_id"] || reg["traceparent"] != parentSample[:36]+connect["span_id"].(string)+"-01" {
		t.Fatal("broken parentage")
	}
	next := record{}
	s.Inject(next)
	if len(next) != 0 {
		t.Fatal("startup replayed")
	}
}
func TestStartupFailurePrivacyAndSampling(t *testing.T) {
	s := NewGeneration(parentSample, "x\ny", "pi", "reload", 2)
	s.Sync()
	failure := errors.New("sensitive")
	if AgentInfo(s.Context(context.Background()), func(context.Context) error { return failure }) != failure {
		t.Fatal("changed failure")
	}
	var batch []record
	s.Finish(false, func(b []record) { batch = b })
	raw, _ := json.Marshal(batch)
	if len(batch) != 3 || strings.Contains(string(raw), "sensitive") || s.state != "" {
		t.Fatal("leaked failure")
	}
	for _, span := range batch {
		if span["status"] != "ERROR" {
			t.Fatal("successful failed span")
		}
	}
	for _, parent := range []string{"invalid", parentSample[:53] + "00", "00-" + strings.Repeat("0", 32) + parentSample[35:]} {
		tr := NewGeneration(parent, "", "pi", "startup", 0)
		tr.Sync()
		tr.Connect()
		reg := record{}
		tr.Inject(reg)
		tr.Finish(true, func([]record) { t.Error("unsampled trace exported") })
		if len(reg) > 0 {
			t.Fatal("invalid context injected")
		}
	}
}
func TestProgressRefusesRedirect(t *testing.T) {
	target := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { t.Error("ticket redirected") }))
	defer target.Close()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { http.Redirect(w, r, target.URL, 307) }))
	defer srv.Close()
	t.Setenv("CHANNEL_RUNNER_URL", "ws"+strings.TrimPrefix(srv.URL, "http"))
	t.Setenv("AIDEV_STARTUP_PROGRESS_URL", srv.URL)
	s := BeginStartup("", "", "", "local", "pi", 1)
	s.Finish(false, nil)
	s.Wait()
}

func TestProgressTerminalRetryAndConflict(t *testing.T) {
	cleanTargets(t)
	for _, status := range []int{503, 409} {
		replies := make(chan string, 6)
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			var v record
			if json.NewDecoder(r.Body).Decode(&v) != nil {
				t.Error("bad event")
				return
			}
			replies <- v["outcome"].(string)
			w.WriteHeader(status)
		}))
		t.Setenv("CHANNEL_RUNNER_URL", "ws"+strings.TrimPrefix(srv.URL, "http"))
		t.Setenv("AIDEV_STARTUP_PROGRESS_URL", srv.URL)
		s := BeginStartup("", "", "", "test", "pi", 1)
		s.Finish(false, nil)
		s.Wait()
		srv.Close()
		want := 2
		if status == 503 {
			want = 3
		}
		if len(replies) != want || <-replies != "started" || <-replies != "failed" {
			t.Fatal("wrong retry policy")
		}
	}
}

func TestUnsampledStartupFailureProgress(t *testing.T) {
	cleanTargets(t)
	events := make(chan record, 8)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var event record
		if json.NewDecoder(r.Body).Decode(&event) != nil {
			t.Error("bad progress")
		}
		events <- event
	}))
	defer srv.Close()
	t.Setenv("CHANNEL_RUNNER_URL", "ws"+strings.TrimPrefix(srv.URL, "http"))
	t.Setenv("AIDEV_STARTUP_PROGRESS_URL", srv.URL)
	t.Setenv("AIDEV_STARTUP_TRACEPARENT", parentSample[:53]+"00")
	s := BeginStartup("", "", "", "local", "pi", 1)
	s.Sync()
	err := AgentInfo(s.Context(context.Background()), func(ctx context.Context) error {
		req, _ := http.NewRequestWithContext(ctx, "GET", "https://example.invalid", nil)
		InjectAgentInfo(req)
		if req.Header.Get("Traceparent") != "" {
			t.Error("unsampled header")
		}
		return Failure(ctx, "invalid_skill", Failure(ctx, "api_http_404", errors.New("private")))
	})
	s.Finish(false, nil)
	s.Wait()
	if err == nil || len(events) != 4 {
		t.Fatal("missing progress")
	}
	for len(events) > 0 {
		event := <-events
		if event["spans"] != nil || event["relay"] != nil {
			t.Fatal("unexpected trace")
		}
		if len(events) == 0 && (event["outcome"] != "failed" || event["detail"] != "api_http_404") {
			t.Fatal("lost failure code")
		}
	}
}

func TestRegistrationDiagnosticAndRetry(t *testing.T) {
	for _, ok := range []bool{true, false} {
		s := NewGeneration("", "", "pi", "startup", 1)
		s.Sync()
		s.Connect()
		s.RegistrationRejected()
		s.Finish(ok, func(rows []record) {
			last := rows[len(rows)-1]
			if strings.Contains(string(encode(rows)), "registration_rejected") == ok || (last["status"] == "OK") != ok {
				t.Error("incorrect registration outcome")
			}
		})
	}
}

func TestDiagnosticAllowlistAndRetryMetadata(t *testing.T) {
	s := NewGeneration("", "", "pi", "startup", 1)
	s.Sync()
	AgentInfo(s.Context(context.Background()), func(ctx context.Context) error {
		h := http.Header{}
		h.Set("X-Request-Id", "old")
		AgentResponse(ctx, 409, h)
		h.Set("X-Request-Id", "private value")
		AgentResponse(ctx, 500, h)
		return Failure(ctx, "api_http_500 private", errors.New("private"))
	})
	s.Finish(false, func(rows []record) {
		attrs := rows[0]["attributes"].(record)
		if attrs["bk.apigw.request_id"] != nil || attrs["http.response.status_code"] != 500 || attrs["aidev.reason"] != "failed" {
			t.Fatal("unsafe metadata")
		}
		rows[0]["status_message"] = "private"
		if strings.Contains(string(encode(rows)), "private") {
			t.Fatal("unsafe OTLP status")
		}
	})
}
func TestPrepareEnclosesConnection(t *testing.T) {
	s := NewGeneration("", "", "pi", "startup", 1)
	s.Sync()
	s.Connect()
	s.Finish(false, func(rows []record) {
		if len(rows) != 3 || rows[1]["end_ns"].(int64) < rows[2]["end_ns"].(int64) || rows[1]["status"] != "ERROR" || rows[0]["status"] != "OK" {
			t.Fatal("wrong startup duration or status")
		}
	})
}
