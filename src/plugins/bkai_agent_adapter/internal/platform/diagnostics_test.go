package platform

import (
	"aidev/adapter/internal/telemetry"
	"context"
	"os"
	"strings"
	"testing"
)

func TestDiagnosticsOnlyInLiveProfile(t *testing.T) {
	_, s := OpenClawFixture(t)
	receiver, e := telemetry.ListenEngine(true)
	must(t, e)
	defer receiver.Close()
	s.BindReceiver(receiver)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	endpoint, key := receiver.Settings()
	cfg, e := readProfile(p.dir, "openclaw.json")
	must(t, e)
	otel := cfg["diagnostics"].(object)["otel"].(object)
	if live.Environment["OTEL_EXPORTER_OTLP_ENDPOINT"] != endpoint || otel["headers"].(object)["Authorization"] != key || otel["captureContent"] != false || otel["metrics"] != false || otel["logs"] != false {
		t.Fatal("diagnostics config")
	}
	raw, e := os.ReadFile(s.Environment["OPENCLAW_CONFIG_PATH"])
	must(t, e)
	if strings.Contains(string(raw), key) || strings.Contains(string(raw), endpoint) {
		t.Fatal("persisted receiver")
	}
}
