package runner

import (
	"context"
	"errors"
	"net/http"
	"strconv"
	"testing"
	"time"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
)

func TestUpgradeVersionOrder(t *testing.T) {
	versions := []string{"0.2.9", "0.2.10", "0.9.99", "1.0.0a1", "1.0.0a9", "1.0.0b1", "1.0.0rc1", "1.0.0rc2", "1.0.0rc10", "1.0.0", "1.0.1a1", "999999999999999999999999.0.0"}
	for i, current := range versions {
		for j, target := range versions {
			if skipUpgrade(current, target) != (i >= j) {
				t.Fatalf("wrong order at %d %d", i, j)
			}
		}
	}
	for _, bad := range []string{"latest", "1.0.1rc01", "1.0.0+local", "01.0.1", "../1.0.1", "99999999999999999999999999999.0.0"} {
		if releaseParts(bad) != nil || skipUpgrade("0.2.90", bad) {
			t.Fatal("invalid target silently skipped")
		}
	}
	if !skipUpgrade("0.2.90", "") {
		t.Fatal("empty target")
	}
}

func TestUpgradeFailureReceipt(t *testing.T) {
	s := setup(t)
	seed(t, s.Journal, "r", "s", 1)
	ws := connect(t, s, func(_ int, reg object) {
		if reg["combined_update"] != false {
			t.Error("advertised unavailable installer")
		}
	})(4)
	for _, msg := range []object{
		{"type": "adapter.upgrade", "epoch": 3, "version": "9.9.9"},
		{"type": "adapter.upgrade", "epoch": 4, "version": Version},
		{"type": "adapter.upgrade", "epoch": 4, "version": "9.9.9", "report_upgrade": true, "reload": object{"generation": 7, "access_token": "private"}},
	} {
		check(t, ws.WriteJSON(msg))
	}
	failure := read(t, ws, "adapter.upgrade_failed")
	if len(failure) != 3 || failure["epoch"] != float64(4) || failure["generation"] != float64(7) {
		t.Fatal("mismatched receipt or extra data")
	}
	check(t, ws.WriteJSON(object{"type": "adapter.upgrade", "epoch": 4, "version": "latest"}))
	if len(read(t, ws, "adapter.upgrade_failed")) != 2 {
		t.Fatal("unexpected fields")
	}
	send(t, ws, "chat.resume", "s", "r", 4, object{"after": 1})
	if read(t, ws, "session.event")["sequence"] != float64(2) {
		t.Fatal("interrupted active version")
	}
}

func TestUpgradeExecFailureKeepsLiveCredentialsAndResume(t *testing.T) {
	s := setup(t)
	seed(t, s.Journal, "run", "session", 1)
	s.Config.Source = "agent_info"
	s.Config.Generation = 1
	s.Config.Revision = protocol.PublishedRevision("v1", 1)
	s.InitialToken = "original"
	started := make(chan struct{}, 1)
	refreshed := make(chan struct{}, 1)
	s.Refresh = func(v string) http.Header {
		if v != "fresh" {
			t.Error("unexpected refresh")
		}
		refreshed <- struct{}{}
		return s.Headers
	}
	s.PrepareUpgrade = func(ctx context.Context, target string) (Activate, error) {
		if timing := InstallerTiming(ctx); timing == nil || timing.parent != "00-11111111111111111111111111111111-2222222222222222-01" || timing.state != "vendor=top" {
			t.Error("lost top-level carrier")
		}
		if target != "9.9.9" {
			return nil, errors.New("invalid target")
		}
		started <- struct{}{}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-refreshed:
		}
		return func(c platform.Config, token string, version int64, proof string, _ *isolation.Handoff) error {
			if c.Version != "v2" || c.Generation != 2 || token != "fresh" || version != 4 || proof != "proof" {
				t.Error("lost state on activation")
			}
			return errors.New("sensitive exec error")
		}, nil
	}
	ws := connect(t, s, func(epoch int, reg object) {
		if reg["combined_update"] != true || reg["generation"] != float64(1) {
			t.Error("capabilities or generation")
		}
	})(1)
	change := object{"generation": 2, "agent_version": "v2", "revision": protocol.PublishedRevision("v2", 2), "proof": "proof", "access_token": "old", "credential_version": 3}
	check(t, ws.WriteJSON(object{"type": "adapter.upgrade", "version": "9.9.9", "epoch": 1, "reload": change, "traceparent": "00-11111111111111111111111111111111-2222222222222222-01", "tracestate": "vendor=top"}))
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("not preparing")
	}
	send(t, ws, "chat.resume", "session", "run", 1, object{"after": 1})
	if read(t, ws, "session.event")["sequence"] != float64(2) {
		t.Fatal("blocked during installation")
	}
	if read(t, ws, "session.event")["sequence"] != float64(3) {
		t.Fatal("missing terminal event")
	}
	check(t, ws.WriteJSON(object{"type": "credential.refresh", "epoch": 1, "version": 4, "access_token": "fresh"}))
	for _, kind := range []string{"adapter.prepared", "adapter.upgrade_failed"} {
		receipt := read(t, ws, kind)
		if len(receipt) != 3 || receipt["generation"] != float64(2) {
			t.Fatal("unsafe receipt")
		}
	}
	send(t, ws, "session.close", "session", "", 1, nil)
	send(t, ws, "chat.resume", "session", "run", 1, object{"after": 1})
	read(t, ws, "session.event")
}

func TestUpgradeInstallerCancelledWithEpoch(t *testing.T) {
	s := setup(t)
	started, done := make(chan struct{}), make(chan struct{})
	s.PrepareUpgrade = func(ctx context.Context, target string) (Activate, error) {
		InstallerTiming(ctx).Discard = func() { close(done) }
		close(started)
		<-ctx.Done()
		return nil, ctx.Err()
	}
	ws := connect(t, s)(2)
	check(t, ws.WriteJSON(object{"type": "adapter.upgrade", "epoch": 2, "version": "1.2.3"}))
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("missing install")
	}
	check(t, ws.Close())
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("installer outlived epoch")
	}
}

func TestUpgradeRejectStaleReloadBeforeInstalling(t *testing.T) {
	s := setup(t)
	s.Config.Source = "agent_info"
	s.Config.Generation = 5
	s.Config.Revision = protocol.PublishedRevision("v1", 5)
	s.PrepareUpgrade = func(context.Context, string) (Activate, error) { t.Error("unexpected install"); return nil, invalid }
	ws := connect(t, s)(7)
	change := object{"generation": 4, "agent_version": "v2", "revision": protocol.PublishedRevision("v2", 4), "proof": "proof", "access_token": "token"}
	check(t, ws.WriteJSON(object{"type": "adapter.upgrade", "epoch": 7, "version": "1.2.3", "reload": change}))
	if read(t, ws, "adapter.upgrade_failed")["generation"] != float64(4) {
		t.Fatal("missing generation")
	}
}

func TestUpgradeTimingsAreBoundToFirstRegistration(t *testing.T) {
	s := setup(t)
	now := monotonicNS()
	if now <= 0 {
		t.Fatal("missing monotonic clock")
	}
	t.Setenv("AIDEV_UPGRADE_PREPARED_NS", strconv.FormatInt(now-7000000, 10))
	t.Setenv("AIDEV_UPGRADE_EXEC_NS", strconv.FormatInt(now, 10))
	accept := connect(t, s, func(epoch int, reg object) {
		if epoch == 1 {
			if reg["exit_ms"] != float64(7) || reg["restart_ms"] == nil || reg["reconnect_ms"] != nil {
				t.Error("initial timing")
			}
		} else if reg["exit_ms"] != nil || reg["restart_ms"] != nil || reg["reconnect_ms"] == nil {
			t.Error("replayed restart timing")
		}
	})
	ws := accept(1)
	check(t, ws.Close())
	accept(2)
}

func TestInvalidRestartTimingAndTrace(t *testing.T) {
	for _, pair := range [][2]string{{"2", "1"}, {"1", "9223372036854775807"}, {"-1", "2"}, {"1", "bad"}} {
		t.Setenv("AIDEV_UPGRADE_PREPARED_NS", pair[0])
		t.Setenv("AIDEV_UPGRADE_EXEC_NS", pair[1])
		if restartTimings() != nil {
			t.Fatal("accepted invalid times")
		}
	}
	v := UpgradeTiming{parent: "00-11111111111111111111111111111111-2222222222222222-01", state: "bad\nstate"}
	if len(v.RestartEnvironment(nil)) != 1 {
		t.Fatal("unsafe state")
	}
	v.parent = "00-00000000000000000000000000000000-2222222222222222-01"
	if len(v.RestartEnvironment(nil)) != 0 {
		t.Fatal("zero parent")
	}
}
func TestUpgradeVerifyFailureReportsOnlyTimings(t *testing.T) {
	s := setup(t)
	s.PrepareUpgrade = func(ctx context.Context, target string) (Activate, error) {
		metrics := InstallerTiming(ctx)
		install, verify := int64(11), int64(0)
		metrics.Install, metrics.Verify, metrics.Failure = &install, &verify, "verify"
		return nil, errors.New("private error")
	}
	ws := connect(t, s)(1)
	check(t, ws.WriteJSON(object{"type": "adapter.upgrade", "epoch": 1, "version": "9.9.9"}))
	failure := read(t, ws, "adapter.upgrade_failed")
	if len(failure) != 5 || failure["install_ms"] != float64(11) || failure["verify_ms"] != float64(0) || failure["failed_stage"] != "verify" {
		t.Fatal("stage or redaction")
	}
}
