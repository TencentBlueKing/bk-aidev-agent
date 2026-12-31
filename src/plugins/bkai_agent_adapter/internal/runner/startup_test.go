package runner

import (
	"context"
	"net/http"
	"strings"
	"testing"

	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/telemetry"
)

func TestRegistrationTraceAndPersistentSession(t *testing.T) {
	s := setup(t)
	s.Config.Mounted = true
	s.Config.Source = "agent_info"
	s.Config.Generation = 1
	s.Config.Revision = protocol.PublishedRevision("v1", 1)
	s.Startup = telemetry.NewGeneration("00-"+strings.Repeat("1", 32)+"-"+strings.Repeat("a", 16)+"-01", "local=test", "pi", "startup", 1)
	s.Startup.Sync()
	s.Reload = func(context.Context, platform.Config, string) (platform.Snapshot, http.Header, error) {
		return s.Snapshot, s.Headers, nil
	}
	accept := connect(t, s, func(epoch int, reg object) {
		if reg["persistent_sessions"] != true {
			t.Fatal("missing capability")
		}
		if epoch == 3 {
			if reg["traceparent"] != nil || reg["tracestate"] != nil {
				t.Fatal("stale trace")
			}
			return
		}
		parent, _ := reg["traceparent"].(string)
		if !strings.HasPrefix(parent, "00-"+strings.Repeat([]string{"", "1", "2"}[epoch], 32)+"-") {
			t.Fatal("wrong registration parent")
		}
	})
	ws := accept(1)
	send(t, ws, "config.reload", "", "", 1, object{"access_token": "next", "agent_version": "v2", "generation": 2, "revision": protocol.PublishedRevision("v2", 2), "proof": "proof", "traceparent": "00-" + strings.Repeat("2", 32) + "-" + strings.Repeat("b", 16) + "-01"})
	ws = accept(2)
	send(t, ws, "chat.resume", "s", "missing", 2, nil)
	read(t, ws, "session.unknown")
	check(t, ws.Close())
	accept(3)
}

func TestReloadDiagnosticsAfterReauthorization(t *testing.T) {
	for _, relay := range []bool{true, false} {
		t.Run(map[bool]string{true: "allowed", false: "denied"}[relay], func(t *testing.T) {
			for _, key := range []string{"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "AIDEV_EXTRA_OTEL_TARGETS"} {
				t.Setenv(key, "")
			}
			s := setup(t)
			s.Config.Generation = 1
			s.Config.Revision = protocol.PublishedRevision("v1", 1)
			s.Startup = telemetry.NewGeneration("", "", "opencode", "startup", 1)
			s.Startup.Sync()
			s.Reload = func(ctx context.Context, c platform.Config, token string) (platform.Snapshot, http.Header, error) {
				return platform.Snapshot{}, nil, telemetry.Failure(ctx, "invalid_prompt", invalid)
			}
			s.Restore = func(ctx context.Context, c platform.Config, old platform.Snapshot, token string) (http.Header, error) {
				return s.Headers, nil
			}
			accept := connectRelay(t, s, func(epoch int) bool { return epoch == 3 || epoch == 2 && relay })
			ws := accept(1)
			send(t, ws, "config.reload", "", "", 1, object{"access_token": "next", "agent_version": "v2", "generation": 2, "revision": protocol.PublishedRevision("v2", 2), "proof": "proof"})
			ws = accept(2)
			if relay {
				spans := read(t, ws, "runner.spans")["spans"].([]any)
				if len(spans) != 5 {
					t.Fatalf("received %d spans", len(spans))
				}
				for i, raw := range spans {
					item := raw.(object)
					if (item["status_message"] == "invalid_prompt") != (i < 2) {
						t.Fatal("misattributed failure")
					}
				}
			}
			send(t, ws, "chat.resume", "s", "missing", 2, nil)
			read(t, ws, "session.unknown")
			check(t, ws.Close())
			ws = accept(3)
			send(t, ws, "chat.resume", "s", "missing", 3, nil)
			read(t, ws, "session.unknown")
		})
	}
}
