package runner

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
)

func check(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func setup(t *testing.T) Settings {
	t.Helper()
	t.Setenv("AIDEV_ENGINE_UID", "")
	root, err := filepath.EvalSymlinks(t.TempDir())
	check(t, err)
	check(t, os.Mkdir(filepath.Join(root, "workspace"), 0700))
	j, err := journal.Open(filepath.Join(root, "journal"), "test")
	check(t, err)
	t.Cleanup(func() { j.Close() })
	return Settings{Journal: j, Ticket: "ticket", Sandbox: "sandbox", Headers: http.Header{"X-Test": []string{"header"}}, Config: platform.Config{Root: root, Engine: "opencode", Version: "v1", Command: []string{filepath.Join(root, "missing")}}, Snapshot: platform.Snapshot{Revision: "snapshot", Path: root}}
}

func connect(t *testing.T, s Settings, inspect ...func(int, object)) func(int) *websocket.Conn {
	t.Helper()
	return connectRelay(t, s, func(int) bool { return false }, inspect...)
}
func connectRelay(t *testing.T, s Settings, relay func(int) bool, inspect ...func(int, object)) func(int) *websocket.Conn {
	t.Helper()
	accepted := make(chan *websocket.Conn, 4)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Test") != "header" {
			t.Error("missing handshake header")
		}
		ws, err := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		accepted <- ws
	}))
	t.Cleanup(server.Close)
	s.URL = "wss" + strings.TrimPrefix(server.URL, "https")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	dialer := &websocket.Dialer{TLSClientConfig: server.Client().Transport.(*http.Transport).TLSClientConfig.Clone()}
	go func() { done <- serve(ctx, s, dialer) }()
	t.Cleanup(func() {
		cancel()
		select {
		case err := <-done:
			if err != context.Canceled {
				t.Error(err)
			}
		case <-time.After(5 * time.Second):
			t.Error("runner leaked")
		}
	})
	return func(epoch int) *websocket.Conn {
		t.Helper()
		select {
		case ws := <-accepted:
			t.Cleanup(func() { ws.Close() })
			reg := read(t, ws, "runner.register")
			if reg["sandbox_id"] != s.Sandbox || reg["ticket"] != s.Ticket || reg["session_multiplex"] != true || len(inspect) == 0 && reg["agent_version"] != "v1" {
				t.Fatal("invalid registration")
			}
			for _, fn := range inspect {
				fn(epoch, reg)
			}
			check(t, ws.WriteJSON(object{"type": "runner.ready", "epoch": epoch, "span_relay": relay(epoch), "session_binding": true, "session_binding_ack": true}))
			return ws
		case <-time.After(5 * time.Second):
			t.Fatal("registration timeout")
			return nil
		}
	}
}
func read(t *testing.T, ws *websocket.Conn, kind string) object {
	t.Helper()
	check(t, ws.SetReadDeadline(time.Now().Add(5*time.Second)))
	var v object
	check(t, ws.ReadJSON(&v))
	if v["type"] != kind {
		t.Fatalf("want %s got %v", kind, v["type"])
	}
	return v
}
func send(t *testing.T, ws *websocket.Conn, kind, session, run string, epoch int, extra object) {
	t.Helper()
	f := object{"type": kind, "session_code": session, "run_id": run, "epoch": epoch}
	for k, v := range extra {
		f[k] = v
	}
	check(t, ws.WriteJSON(f))
}
func seed(t *testing.T, j *journal.Journal, run, session string, n int) {
	t.Helper()
	_, err := j.Claim(run, session, "fp")
	check(t, err)
	var events []protocol.Event
	for i := 0; i < n; i++ {
		events = append(events, protocol.Event{"type": "CUSTOM", "name": "test"})
	}
	events = append(events, protocol.Event{"type": "RUN_FINISHED"})
	check(t, j.Append(run, events, true))
}

func TestWindowAndReconnect(t *testing.T) {
	s := setup(t)
	seed(t, s.Journal, "r", "s", 65)
	seed(t, s.Journal, "other", "t", 0)
	accept := connect(t, s)
	ws := accept(7)
	send(t, ws, "chat.resume", "s", "r", 7, nil)
	for i := 1; i <= 64; i++ {
		e := read(t, ws, "session.event")
		if e["sequence"] != float64(i) || e["runId"] != "r" || e["threadId"] != "s" {
			t.Fatal("event order")
		}
	}
	send(t, ws, "event.ack", "s", "r", 7, object{"sequence": 65})
	send(t, ws, "event.ack", "s", "r", 6, object{"sequence": 64})
	send(t, ws, "chat.resume", "s", "r", 7, nil)
	read(t, ws, "session.busy")
	send(t, ws, "chat.resume", "t", "other", 7, nil)
	for i := 0; i < 2; i++ {
		if read(t, ws, "session.event")["session_code"] != "t" {
			t.Fatal("blocked unrelated session")
		}
	}
	send(t, ws, "event.ack", "s", "r", 7, object{"sequence": 1})
	if read(t, ws, "session.event")["sequence"] != float64(65) {
		t.Fatal("ack window")
	}
	check(t, ws.Close())
	ws = accept(8)
	send(t, ws, "chat.resume", "s", "r", 7, nil)
	send(t, ws, "chat.resume", "t", "r", 8, nil)
	read(t, ws, "session.unknown")
	send(t, ws, "chat.resume", "s", "r", 8, object{"after": 65})
	for i := 66; i <= 67; i++ {
		e := read(t, ws, "session.event")
		if e["sequence"] != float64(i) || e["epoch"] != float64(8) {
			t.Fatal("wrong reconnect cursor")
		}
	}
}

func TestBindingAckAndClose(t *testing.T) {
	s := setup(t)
	seed(t, s.Journal, "r", "s", 0)
	check(t, s.Journal.SeedSession("s", "bound"))
	ws := connect(t, s)(1)
	send(t, ws, "chat.resume", "s", "r", 1, nil)
	if read(t, ws, "session.bound")["remote_session_id"] != "bound" {
		t.Fatal("wrong binding")
	}
	read(t, ws, "session.event")
	send(t, ws, "session.bound.ack", "s", "r", 1, object{"remote_session_id": "foreign"})
	send(t, ws, "chat.resume", "s", "r", 1, nil)
	read(t, ws, "session.busy")
	send(t, ws, "session.close", "s", "", 1, nil)
	send(t, ws, "chat.resume", "s", "r", 1, object{"after": 1})
	read(t, ws, "session.bound")
	send(t, ws, "session.bound.ack", "s", "r", 1, object{"remote_session_id": "bound"})
	if read(t, ws, "session.event")["sequence"] != float64(2) {
		t.Fatal("terminal missing")
	}
}

func TestControlValidationAndSubmit(t *testing.T) {
	s := setup(t)
	ws := connect(t, s)(2)
	check(t, ws.WriteMessage(websocket.TextMessage, []byte("bad")))
	for _, bad := range []any{nil, "0", -1, true, 1.1} {
		send(t, ws, "chat.resume", "s", "r", 2, object{"after": bad})
		read(t, ws, "session.error")
	}
	send(t, ws, "chat.submit", "s", "r", 2, object{"text": "hello", "require_existing": true})
	read(t, ws, "session.event")
	if read(t, ws, "session.event")["event"].(object)["code"] != "SESSION_NOT_RECOVERABLE" {
		t.Fatal("missing context")
	}
	send(t, ws, "chat.submit", "s", "r", 2, object{"text": "other"})
	read(t, ws, "session.error")
	send(t, ws, "chat.submit", "s", "new", 2, object{"text": "hello"})
	read(t, ws, "session.event")
	if read(t, ws, "session.event")["event"].(object)["code"] != "ACP_NOT_DISPATCHED" {
		t.Fatal("missing failed dispatch")
	}
}

func TestCancelOwnership(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m := &manager{active: map[string]*task{"s": {run: "r", cancel: cancel}}}
	ch := channel{manager: m}
	for _, f := range []frame{{Type: "chat.cancel", Session: "s", Run: "other"}, {Type: "chat.cancel", Session: "other", Run: "r"}, {Type: "session.close", Session: "s"}} {
		check(t, ch.handle(f))
		if ctx.Err() != nil {
			t.Fatal("cancelled wrong task")
		}
	}
	check(t, ch.handle(frame{Type: "chat.cancel", Session: "s", Run: "r"}))
	if ctx.Err() == nil {
		t.Fatal("cancel not delivered")
	}
}

func TestRunnerAddress(t *testing.T) {
	s := setup(t)
	for _, addr := range []string{"https://a", "ws://a:", "wss://user@host", "wss://host#x", "ws://a:0", "wss://host:65536", "ws://a b", "ws://a\\x"} {
		s.URL = addr
		if validate(s) == nil {
			t.Fatal("unsafe address")
		}
	}
	s.URL = "wss://example.org/connect"
	check(t, validate(s))
}

func TestClosedSessionCanReplayWithoutDispatch(t *testing.T) {
	s := setup(t)
	seed(t, s.Journal, "r", "s", 1)
	ch := channel{manager: &manager{Settings: s}, subs: map[string]*subscriber{}}
	check(t, ch.handle(frame{Type: "chat.resume", Session: "s", Run: "r", After: json.RawMessage("1")}))
	check(t, ch.handle(frame{Type: "session.close", Session: "s"}))
	if len(ch.subs) != 0 {
		t.Fatal("subscription retained")
	}
	events, err := s.Journal.Replay("r", 1)
	check(t, err)
	if len(events) != 2 {
		t.Fatal("close modified the journal")
	}
}

// The child remains in session/prompt until the runner explicitly cancels it.
func TestMain(m *testing.M) {
	if os.Getenv("RUNNER_TEST_CHILD") != "1" {
		os.Exit(m.Run())
	}
	if os.Getenv("CHANNEL_RUNNER_TICKET") != "" || os.Getenv("AIDEV_ACCESS_TOKEN") != "" {
		os.Exit(3)
	}
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for {
		var req struct {
			ID     int
			Method string
			Params object
		}
		if in.Decode(&req) != nil {
			os.Exit(0)
		}
		result := object{}
		switch req.Method {
		case "initialize":
			result["protocolVersion"] = 1
		case "session/new":
			result["sessionId"] = "remote"
		case "session/prompt":
			out.Encode(object{"jsonrpc": "2.0", "method": "session/update", "params": object{"sessionId": "remote", "update": object{"sessionUpdate": "agent_message_chunk", "content": object{"type": "text", "text": "partial"}}}})
			var stop struct {
				Method string
				Params object
			}
			if in.Decode(&stop) != nil || stop.Method != "session/cancel" || stop.Params["sessionId"] != "remote" {
				os.Exit(7)
			}
			result["stopReason"] = "cancelled"
		default:
			os.Exit(8)
		}
		out.Encode(object{"jsonrpc": "2.0", "id": req.ID, "result": result})
	}
}

func TestLiveTurnSurvivesReconnectAndCancels(t *testing.T) {
	t.Setenv("CHANNEL_RUNNER_TICKET", "private")
	t.Setenv("AIDEV_ACCESS_TOKEN", "private")
	s := setup(t)
	exe, err := os.Executable()
	check(t, err)
	s.Config.Command = []string{exe}
	s.Config.EngineEnv = map[string]string{"RUNNER_TEST_CHILD": "1"}
	accept := connect(t, s)
	ws := accept(1)
	send(t, ws, "chat.submit", "s", "r", 1, object{"text": "start"})
	var seq int
	for seq < 3 {
		var v object
		check(t, ws.ReadJSON(&v))
		if v["type"] == "session.bound" {
			continue
		}
		if v["type"] != "session.event" {
			t.Fatal("unexpected frame")
		}
		seq++
		if v["sequence"] != float64(seq) {
			t.Fatal("wrong order")
		}
	}
	check(t, ws.Close())
	ws = accept(2)
	send(t, ws, "chat.resume", "s", "r", 2, object{"after": 3, "remote_session_id": "remote"})
	send(t, ws, "chat.cancel", "s", "r", 2, nil)
	tail := read(t, ws, "session.event")
	if tail["event"].(object)["type"] != "TEXT_MESSAGE_END" {
		t.Fatal("unclosed message")
	}
	last := read(t, ws, "session.event")
	if last["event"].(object)["code"] != "CANCELLED" {
		t.Fatal("unconfirmed cancellation")
	}
	remote, err := s.Journal.RemoteSession("s")
	check(t, err)
	if remote != "remote" {
		t.Fatal("lost confirmed session")
	}
}

func TestReloadAndRegistrationReceipt(t *testing.T) {
	s := setup(t)
	s.Config.Generation = 4
	s.Config.Revision = protocol.PublishedRevision("v1", 4)
	s.Reload = func(ctx context.Context, c platform.Config, token string) (platform.Snapshot, http.Header, error) {
		if token != "next" || c.Version != "v2" || c.Generation != 5 || c.Revision != protocol.PublishedRevision("v2", 5) {
			t.Error("incorrect reload")
		}
		return platform.Snapshot{Path: s.Config.Root, Revision: "new"}, s.Headers, nil
	}
	accept := connect(t, s, func(epoch int, reg object) {
		if epoch == 1 {
			return
		}
		if reg["agent_version"] != "v2" || reg["generation"] != float64(5) || reg["applied_revision"] != protocol.PublishedRevision("v2", 5) {
			t.Fatal("wrong applied generation")
		}
		if epoch == 2 && reg["reload_proof"] != "proof" {
			t.Fatal("missing receipt")
		}
		if epoch == 3 && reg["reload_proof"] != nil {
			t.Fatal("reused receipt")
		}
	})
	ws := accept(1)
	change := object{"access_token": "next", "agent_version": "v2", "generation": 5, "revision": protocol.PublishedRevision("v2", 5), "proof": "proof"}
	send(t, ws, "config.reload", "", "", 0, change)
	send(t, ws, "config.reload", "", "", 1, object{"access_token": "old", "agent_version": "v1", "generation": 4, "revision": s.Config.Revision, "proof": "bad"})
	send(t, ws, "chat.resume", "s", "missing", 1, nil)
	read(t, ws, "session.unknown")
	send(t, ws, "config.reload", "", "", 1, change)
	ws = accept(2)
	send(t, ws, "chat.resume", "s", "missing", 2, nil)
	read(t, ws, "session.unknown")
	check(t, ws.Close())
	accept(3)
}
func TestDeniedReloadCannotChangeSnapshot(t *testing.T) {
	s := setup(t)
	s.Reload = func(context.Context, platform.Config, string) (platform.Snapshot, http.Header, error) {
		return platform.Snapshot{}, nil, invalid
	}
	m := manager{Settings: s, ctx: context.Background(), pending: &protocol.Reload{Generation: 5, Proof: "p", AccessToken: "next"}}
	if m.applyReload() == nil || m.proof != "" || m.Snapshot.Revision != s.Snapshot.Revision || m.Config.Generation != s.Config.Generation {
		t.Fatal("unexpected activation")
	}
}

func TestRefreshThenRollbackReceipt(t *testing.T) {
	s := setup(t)
	s.Config.Generation = 4
	s.Config.Revision = protocol.PublishedRevision("v1", 4)
	s.Refresh = func(token string) http.Header {
		if token != "latest" {
			t.Error("wrong credential accepted")
		}
		return s.Headers
	}
	s.Reload = func(ctx context.Context, c platform.Config, token string) (platform.Snapshot, http.Header, error) {
		if token != "latest" || c.Generation != 5 {
			t.Error("credential reverted on reload")
		}
		return platform.Snapshot{}, nil, invalid
	}
	s.Restore = func(ctx context.Context, c platform.Config, old platform.Snapshot, token string) (http.Header, error) {
		if token != "latest" || c.Generation != 4 || old.Revision != "snapshot" {
			t.Error("invalid rollback input")
		}
		return s.Headers, nil
	}
	accept := connect(t, s, func(epoch int, reg object) {
		if reg["credential_refresh"] != true || reg["agent_version"] != "v1" || reg["generation"] != float64(4) {
			t.Fatal("incorrect active generation")
		}
		if epoch == 2 {
			if reg["reload_failed"] != true || reg["reload_proof"] != "proof" {
				t.Fatal("missing failed receipt")
			}
		} else if reg["reload_failed"] != nil || reg["reload_proof"] != nil {
			t.Fatal("unexpected receipt")
		}
	})
	ws := accept(1)
	for _, u := range []object{
		{"version": 4, "access_token": " latest "},
		{"version": 4, "access_token": "conflict"},
		{"version": 2, "access_token": "stale"},
		{"version": 5, "access_token": "bad\nvalue"},
		{"version": true, "access_token": "bad"},
	} {
		send(t, ws, "credential.refresh", "", "", 1, u)
	}
	send(t, ws, "credential.refresh", "", "", 0, object{"version": 7, "access_token": "obsolete"})
	send(t, ws, "config.reload", "", "", 1, object{"access_token": "stale", "credential_version": 2, "agent_version": "v2", "generation": 5, "revision": protocol.PublishedRevision("v2", 5), "proof": "proof"})
	ws = accept(2)
	send(t, ws, "chat.resume", "s", "missing", 2, nil)
	read(t, ws, "session.unknown")
	check(t, ws.Close())
	accept(3)
}

func TestCredentialOrdering(t *testing.T) {
	m := manager{}
	v := int64(3)
	if !m.mergeCredential("first", nil) || !m.mergeCredential("new", &v) {
		t.Fatal("initialization failed")
	}
	if !m.mergeCredential("unversioned", nil) || m.token != "new" {
		t.Fatal("unversioned overwrite")
	}
	if !m.mergeCredential("conflict", &v) || m.token != "new" {
		t.Fatal("same version overwrite")
	}
	v++
	if !m.mergeCredential("newest", &v) || m.token != "newest" {
		t.Fatal("new version rejected")
	}
}

func TestNoRollbackOnAccessRevocation(t *testing.T) {
	s := setup(t)
	s.Reload = func(context.Context, platform.Config, string) (platform.Snapshot, http.Header, error) {
		return platform.Snapshot{}, nil, platform.ErrAccessRevoked
	}
	s.Restore = func(context.Context, platform.Config, platform.Snapshot, string) (http.Header, error) {
		t.Fatal("restored revoked authorization")
		return nil, nil
	}
	m := manager{Settings: s, ctx: context.Background(), pending: &protocol.Reload{Generation: 2, AccessToken: "next", Proof: "test"}}
	if m.applyReload() != platform.ErrAccessRevoked || m.proof != "" {
		t.Fatal("denial not propagated")
	}
}

func TestRestoreFailureStopsRegistration(t *testing.T) {
	s := setup(t)
	s.Reload = func(context.Context, platform.Config, string) (platform.Snapshot, http.Header, error) {
		return platform.Snapshot{}, nil, invalid
	}
	s.Restore = func(context.Context, platform.Config, platform.Snapshot, string) (http.Header, error) {
		return nil, platform.ErrAccessRevoked
	}
	m := manager{Settings: s, ctx: context.Background(), pending: &protocol.Reload{Generation: 2, AccessToken: "next", Proof: "test"}}
	if m.applyReload() != platform.ErrAccessRevoked || m.proof != "" || m.failed {
		t.Fatal("rollback failure was acknowledged")
	}
}

func TestImageMetadataIsCheckedBeforeClaim(t *testing.T) {
	s := setup(t)
	ws := connect(t, s)(1)
	send(t, ws, "chat.submit", "s", "image", 1, object{"text": "image", "images": []object{{"path": "../outside.png"}}})
	read(t, ws, "session.error")
	exists, _, err := s.Journal.RunState("image", "s")
	check(t, err)
	if exists {
		t.Fatal("invalid attachment claimed a run")
	}
	send(t, ws, "chat.submit", "s", "image", 1, object{"text": "image", "images": []object{{"path": "file.png"}}})
	read(t, ws, "session.event")
	if read(t, ws, "session.event")["event"].(object)["code"] != "VISION_UNAVAILABLE" {
		t.Fatal("attachment silently ignored")
	}
}

func TestPiRejectsRemoteOutsideSessionDirectory(t *testing.T) {
	s := setup(t)
	s.Config.Engine = "pi"
	file := filepath.Join(s.Config.Root, "workspace", "other.jsonl")
	check(t, os.WriteFile(file, []byte("private"), 0600))
	ws := connect(t, s)(1)
	send(t, ws, "chat.submit", "s", "r", 1, object{"text": "hello", "remote_session_id": file, "require_existing": true})
	read(t, ws, "session.event")
	if read(t, ws, "session.event")["event"].(object)["code"] != "SESSION_NOT_RECOVERABLE" {
		t.Fatal("invalid Pi session accepted")
	}
	saved, err := s.Journal.RemoteSession("s")
	check(t, err)
	if saved != "" {
		t.Fatal("invalid session persisted")
	}
}

func TestSpanRelayRetry(t *testing.T) {
	peers := make(chan *websocket.Conn, 2)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		peer, e := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if e != nil {
			t.Error(e)
			return
		}
		peers <- peer
	}))
	defer srv.Close()
	open := func() (*websocket.Conn, *websocket.Conn) {
		client, _, e := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(srv.URL, "http"), nil)
		check(t, e)
		peer := <-peers
		t.Cleanup(func() { peer.Close(); client.Close() })
		return client, peer
	}
	epoch := int64(4)
	ch := channel{manager: &manager{changed: make(chan struct{}, 1)}, ready: readyFrame{Epoch: &epoch}}
	for i := 0; i < 33; i++ {
		ch.spans = append(ch.spans, object{"ordinal": i})
	}
	check(t, ch.sendSpans())
	if len(ch.spans) != 33 {
		t.Fatal("unnegotiated relay")
	}
	ch.relay = true
	ch.ws, _ = open()
	check(t, ch.ws.Close())
	if ch.sendSpans() == nil || len(ch.spans) != 33 {
		t.Fatal("dropped failed batch")
	}
	var peer *websocket.Conn
	epoch++
	ch.ws, peer = open()
	for i, want := range []int{32, 1} {
		check(t, ch.sendSpans())
		f := read(t, peer, "runner.spans")
		batch := f["spans"].([]any)
		if len(batch) != want || batch[0].(object)["ordinal"] != float64(i*32) || f["epoch"] != float64(epoch) {
			t.Fatal("wrong retry order or epoch")
		}
	}
	if len(ch.spans) != 0 {
		t.Fatal("retained delivered spans")
	}
}

func TestDirectGatewayFailurePreventsRegistration(t *testing.T) {
	s := setup(t)
	s.Config.Engine = "openclaw"
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	dialed := false
	s.URL = "ws://127.0.0.1:1"
	dialer := &websocket.Dialer{NetDialContext: func(context.Context, string, string) (net.Conn, error) { dialed = true; return nil, invalid }}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := serve(ctx, s, dialer); err == nil || ctx.Err() != nil || dialed {
		t.Fatal("unready gateway reached registration")
	}
}

func TestInvalidReplayCursorReleasesOnlySubscription(t *testing.T) {
	s := setup(t)
	seed(t, s.Journal, "r", "s", 0)
	ws := connect(t, s)(2)
	send(t, ws, "chat.resume", "s", "r", 2, object{"after": 3})
	err := read(t, ws, "session.error")
	if err["session_code"] != "s" || err["run_id"] != "r" || err["error"] != "ValueError" {
		t.Fatal("missing scoped cursor error")
	}
	send(t, ws, "chat.resume", "s", "r", 2, object{"after": 1})
	last := read(t, ws, "session.event")
	if last["sequence"] != float64(2) || last["runId"] != "r" {
		t.Fatal("subscription not restored")
	}
}

func TestSessionModelAdmission(t *testing.T) {
	m := manager{active: map[string]*task{"s": {run: "occupied"}}}
	model := "provider/model"
	f := frame{Session: "s", Run: "next", Model: &model}
	for _, engine := range []string{"pi", "hermes", "opencode", "openclaw"} {
		m.Config.Engine = engine
		m.Config.Provider = "gateway"
		got := m.submit(f)
		if engine == "openclaw" && got != "Busy" || engine != "openclaw" && got != "ValueError" {
			t.Fatal(engine, got)
		}
	}
	model = "bad model"
	if m.submit(f) != "ValueError" {
		t.Fatal("bad model")
	}
}
