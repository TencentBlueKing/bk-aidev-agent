//go:build handoffinterop

package platform_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/runner"
)

// Started by test_native_wheel.py via Python's unextended handoff_v1.
// The old gateway must be gone before sync. Only the journal and engine
// session survive this first upgrade, never the old model authorization.
func TestPythonHandoff(t *testing.T) {
	root := os.Getenv("TEST_ROOT")
	if root == "" || strconv.Itoa(os.Getpid()) != os.Getenv("TEST_OWNER") {
		t.Fatal("not the original adapter")
	}
	in, err := isolation.ReceiveHandoff("test")
	if err != nil || in == nil {
		t.Fatal("missing transfer", err)
	}
	defer in.Close()
	if in.Engine != "hermes" || in.Hermes != nil || in.Model == nil || in.Trace == nil || in.Stop == nil {
		t.Fatal("expected legacy state")
	}
	if in.ForEngine("hermes") != nil || in.Model != nil || in.Trace != nil || in.TraceToken != "" {
		t.Fatal("legacy state retained")
	}
	if b, e := os.ReadFile(filepath.Join(root, "retired")); e != nil || string(b) != "retired" {
		t.Fatal("old gateway still active")
	}
	t.Setenv("TMPDIR", root)
	c, s := platform.RestartHermesFixture(t, root)
	python := os.Getenv("TEST_PYTHON")
	gateway := filepath.Join(root, "gateway")
	if err := os.WriteFile(gateway, []byte("#!"+python+"\n"+hermesGatewayPeer), 0700); err != nil {
		t.Fatal(err)
	}
	c.HermesGateway = []string{gateway, "gateway", "run"}
	c.Command = []string{python, "-I", "-B", "-c", hermesPeer}
	c.Timeout = 8
	c.Source = "agent_info"
	c.Revision = protocol.PublishedRevision(c.Version, c.Generation)
	j, err := journal.Open(filepath.Join(root, "journal"), c.Identity())
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	accepted := make(chan *websocket.Conn, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, e := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if e != nil {
			t.Error(e)
			return
		}
		select {
		case accepted <- ws:
		default:
			ws.Close()
		}
	}))
	defer server.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	done := make(chan error, 1)
	go func() {
		done <- runner.Serve(ctx, runner.Settings{Config: c, Snapshot: s, Journal: j, Ticket: "test", Sandbox: "test", URL: "ws" + strings.TrimPrefix(server.URL, "http")})
	}()
	defer func() { cancel(); <-done }()
	var ws *websocket.Conn
	select {
	case ws = <-accepted:
	case <-ctx.Done():
		t.Fatal("registration timeout")
	}
	defer ws.Close()
	type frame = map[string]any
	read := func(kind string) frame {
		t.Helper()
		var f frame
		ws.SetReadDeadline(time.Now().Add(10 * time.Second))
		if e := ws.ReadJSON(&f); e != nil || f["type"] != kind {
			t.Fatal("expected", kind, "got", f["type"], e)
		}
		return f
	}
	send := func(f frame) {
		t.Helper()
		f["epoch"] = 2
		if e := ws.WriteJSON(f); e != nil {
			t.Fatal(e)
		}
	}
	reg := read("runner.register")
	if reg["sandbox_id"] != "test" || reg["generation"] != float64(7) || reg["adapter_version"] != runner.Version || reg["gateway_ready_ms"] != nil {
		t.Fatal("invalid cold registration")
	}
	send(frame{"type": "runner.ready", "session_binding": true, "session_binding_ack": true})
	send(frame{"type": "chat.resume", "session_code": "thread", "run_id": "old", "after": 1})
	bound := read("session.bound")
	if bound["remote_session_id"] != "sid" || bound["run_id"] != "old" {
		t.Fatal("lost session binding")
	}
	send(frame{"type": "session.bound.ack", "session_code": "thread", "run_id": "old", "remote_session_id": "sid"})
	f := read("session.event")
	if f["sequence"] != float64(2) || f["eventId"] != "old:2" || f["event"].(frame)["type"] != "RUN_FINISHED" {
		t.Fatal("invalid resume cursor")
	}
	send(frame{"type": "chat.submit", "session_code": "thread", "run_id": "new", "remote_session_id": "sid", "require_existing": true, "text": "question"})
	answered := false
	for {
		f := read("session.event")
		if f["runId"] != "new" {
			t.Fatal("duplicate prior run")
		}
		event := f["event"].(frame)
		switch event["type"] {
		case "RUN_ERROR":
			t.Fatal("continued turn failed", event["code"])
		case "TEXT_MESSAGE_CONTENT":
			answered = event["delta"] == "hermes-answer"
		case "RUN_FINISHED":
			starts, e := os.ReadFile(filepath.Join(root, "hermes-runtime", "starts"))
			if !answered || e != nil || string(starts) != "start\n" {
				t.Fatal("expected one cold start and a response")
			}
			return
		}
	}
}
