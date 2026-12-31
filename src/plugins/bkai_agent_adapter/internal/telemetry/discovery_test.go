package telemetry

import (
	"sync"
	"testing"
)

func TestDiscoveryGenerationClosesBeforeRegistration(t *testing.T) {
	cleanTargets(t)
	first := NewGeneration("", "", "openclaw", "reload", 9)
	first.Sync()
	d := first.Discovery()
	active := make([]*Discovery, 64)
	for i := range active {
		active[i] = d.Begin("openclaw", "/tools/", "", nil)
	}
	var wg sync.WaitGroup
	for _, a := range active {
		wg.Add(1)
		go func(a *Discovery) { defer wg.Done(); a.Transport(true); a.Finish(false) }(a)
	}
	first.Connect()
	wg.Wait()
	if d.Begin("openclaw", "/tools/", "", nil) != nil {
		t.Fatal("late startup diagnostics")
	}
	if len(first.spans) > 34 || first.reason != "" {
		t.Fatal("late failure or unbounded buffer")
	}
	second := NewGeneration("", "", "openclaw", "rollback", 8)
	second.Sync()
	if second.Discovery() == d {
		t.Fatal("reused tracker")
	}
	a := second.Discovery().Begin("openclaw", "/tools/", "", nil)
	a.Transport(false)
	a.Finish(false)
	rows := second.FinishReload()
	if len(rows) != 3 || rows[2]["status_message"] != "mcp_discover_unavailable" || rows[0]["trace_id"] != second.trace || rows[0]["parent_span_id"] != second.prepare {
		t.Fatal("failed rollback lost diagnosis")
	}
}
