// Package runner bridges the Channel WebSocket and durable ACP turns.
// The connection loop owns subscriptions. Engine tasks survive a disconnect.
package runner

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"os"
	"regexp"

	"strconv"
	"strings"
	"sync"
	"time"
	"unicode"

	"github.com/gorilla/websocket"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/telemetry"
)

const (
	windowSize      = 64
	deliveryTimeout = 30 * time.Second
	bindingTimeout  = 2 * time.Second
	heartbeat       = 15 * time.Second
)

var invalid = errors.New("invalid runner configuration")

type object = map[string]any

// Version may be set by the release build using -ldflags -X.
var Version = "0.0.0+go.local"

type Settings struct {
	Incoming                  *isolation.Handoff
	Startup                   *telemetry.Startup
	PrepareUpgrade            func(context.Context, string) (Activate, error)
	CredentialVersion         int64
	InitialToken, ReloadProof string
	Refresh                   func(string) http.Header
	Restore                   func(context.Context, platform.Config, platform.Snapshot, string) (http.Header, error)
	Reload                    func(context.Context, platform.Config, string) (platform.Snapshot, http.Header, error)
	URL, Ticket, Sandbox      string
	Headers                   http.Header
	Config                    platform.Config
	Snapshot                  platform.Snapshot
	Journal                   *journal.Journal
}

type task struct {
	run    string
	cancel context.CancelFunc
}
type manager struct {
	gatewayReady         *int64
	restart              object
	disconnected         time.Time
	meter                *telemetry.Meter
	receiver             *telemetry.Receiver
	exporter             *telemetry.Group
	relay                bool
	spans                []object
	reloadFailure        []object
	resident             *acp.Resident
	pending              *protocol.Reload
	proof                string
	credentialVersion    int64
	token                string
	failed               bool
	attempts, deliveries int
	Settings
	ctx     context.Context
	mu      sync.Mutex
	active  map[string]*task
	wg      sync.WaitGroup
	changed chan struct{}
}

func (m *manager) configureTelemetry() {
	m.meter = telemetry.EngineMeter(m.Config.Engine)
	m.exporter = telemetry.NewGroup(m.Snapshot.TraceTargets(), m.Config.App, true, m.mirrorSpans)
	m.Snapshot.BindReceiver(m.receiver)
	m.receiver.Reset(m.submitSpans)
}
func (m *manager) stopTelemetry() {
	m.receiver.Reset(nil)
	m.meter.Close()
	m.meter = nil
	m.exporter.Close()
	m.exporter = nil
}
func (m *manager) submitSpans(batch []object) {
	m.submitTurn(batch, "")
}
func (m *manager) submitTurn(batch []object, parent string) {
	if !m.exporter.SubmitTurn(batch, parent) || len(batch) == 0 {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.relay && len(m.spans)+len(batch) <= 256 {
		m.spans = append(m.spans, telemetry.FilterContent(batch, telemetry.GlobalCapture())...)
		m.notify()
	}
}
func (m *manager) mirrorSpans(batch []object, status string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if !m.relay || len(batch) == 0 || len(m.spans)+len(batch) > 256 {
		return
	}
	// Other exporters can still be encoding the same records.
	for _, span := range telemetry.FilterContent(batch, telemetry.GlobalCapture()) {
		copySpan := object{}
		for k, v := range span {
			copySpan[k] = v
		}
		attrs, _ := span["attributes"].(object)
		out := object{}
		for k, v := range attrs {
			out[k] = v
		}
		out["aidev.otel.export.status"] = status
		copySpan["attributes"] = out
		m.spans = append(m.spans, copySpan)
	}
	m.notify()
}
func (m *manager) notify() error {
	select {
	case m.changed <- struct{}{}:
	default:
	}
	return nil
}
func (m *manager) cancelRun(session, run string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if t := m.active[session]; t != nil && t.run == run {
		t.cancel()
	}
}

var modelCode = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$`)

func (m *manager) submit(f frame) string {
	images, err := acp.NormalizeImages(f.Images)
	if err != nil || f.Model != nil && (m.Config.Engine != "openclaw" || m.Config.Provider == "" || !modelCode.MatchString(*f.Model)) {
		return "ValueError"
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if t := m.active[f.Session]; t != nil && t.run != f.Run {
		return "Busy"
	}
	turn := acp.Turn{Meter: m.meter, Resident: m.resident, Images: images, Config: m.Config, Snapshot: m.Snapshot, Journal: m.Journal, Run: f.Run, Thread: f.Session, Text: f.Text, Shutdown: m.ctx.Done()}
	if f.Model != nil {
		turn.Model = *f.Model
	}
	limit := m.Config.MaxPending
	if limit == 0 {
		limit = 32
	}
	if len(m.active) >= limit {
		exists, _, err := m.Journal.RunState(f.Run, f.Session)
		if err != nil || !exists {
			return "RuntimeError"
		}
	}
	created, err := turn.Claim()
	if err != nil {
		return "ValueError"
	}
	if !created {
		return ""
	}
	remote, err := m.Journal.RemoteSession(f.Session)
	if err == nil && remote == "" && f.Remote != "" {
		var conflict bool
		conflict, err = m.Journal.BoundToOtherThread(f.Session, f.Remote)
		if conflict || m.Config.Engine == "pi" && !acp.ExistingPiSession(m.Config.StateRoot(), f.Remote) {
			err = invalid
		}
		if err == nil {
			err = m.Journal.SeedSession(f.Session, f.Remote)
			remote = f.Remote
		}
	}
	if err != nil || f.RequireExisting && remote == "" {
		if m.Journal.Abort(f.Run, "SESSION_NOT_RECOVERABLE", "Invalid or missing ACP session binding") != nil {
			return "JournalError"
		}
		return ""
	}
	if m.relay || m.exporter != nil {
		parent, _ := f.TraceParent.(string)
		turn.Trace = acp.NewTurnTrace(parent)
		turn.Trace.EnableCapture(m.exporter.Capture())
		var queued int64
		_ = json.Unmarshal(f.Queued, &queued)
		state, _ := f.TraceState.(string)
		turn.Trace.Queue(queued, state)
	}
	ctx, cancel := context.WithCancel(m.ctx)
	m.active[f.Session] = &task{run: f.Run, cancel: cancel}
	m.wg.Add(1)
	go func() {
		defer m.wg.Done()
		defer cancel()
		m.receiver.Own(turn.Trace.ID())
		if err := turn.Execute(ctx, m.notify); err != nil {
			_ = m.Journal.Abort(f.Run, "EXECUTION_UNKNOWN", "ACP execution interrupted; outcome unknown")
		}
		serving, _ := f.Serving.(object)
		parent, _ := serving["traceparent"].(string)
		m.submitTurn(turn.Spans(), parent)
		m.mu.Lock()
		delete(m.active, f.Session)
		m.mu.Unlock()
		m.notify()
	}()
	return ""
}

func validate(s Settings) error {
	u, err := url.Parse(s.URL)
	if err != nil || u.Hostname() == "" || u.User != nil || strings.ContainsAny(s.URL, "#\\") || strings.IndexFunc(s.URL, func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) }) >= 0 || strings.HasSuffix(u.Host, ":") || u.Scheme != "wss" && u.Scheme != "ws" {
		return invalid
	}
	if port := u.Port(); port != "" {
		n, err := strconv.Atoi(port)
		if err != nil || n < 1 || n > 65535 {
			return invalid
		}
	}
	if strings.TrimSpace(s.Ticket) == "" || s.Sandbox == "" || s.Journal == nil {
		return invalid
	}
	return nil
}

func (m *manager) readyGateway() error {
	if m.Config.Engine != "openclaw" || !openclaw.Direct() || m.resident == nil {
		return nil
	}
	started := time.Now()
	if err := m.resident.ReadyGateway(m.ctx, m.Config, m.Snapshot); err != nil {
		return err
	}
	ms := time.Since(started).Milliseconds()
	m.gatewayReady = &ms
	return nil
}

func Serve(ctx context.Context, s Settings) error {
	return serve(ctx, s, &websocket.Dialer{HandshakeTimeout: 15 * time.Second})
}
func serve(ctx context.Context, s Settings, dialer *websocket.Dialer) error {
	if err := validate(s); err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(ctx)
	m := &manager{restart: restartTimings(), Settings: s, ctx: ctx, proof: s.ReloadProof, token: s.InitialToken, credentialVersion: s.CredentialVersion, active: map[string]*task{}, changed: make(chan struct{}, 1)}
	if st, e := os.Stat("/app/runtime/node_modules/openclaw/dist/extensions/diagnostics-otel"); s.Config.Engine == "openclaw" && e == nil && st.IsDir() {
		if s.Incoming != nil && s.Incoming.Trace != nil {
			m.receiver = telemetry.ResumeEngine(s.Incoming.Trace, s.Incoming.TraceToken, openclaw.Direct())
			s.Incoming.Trace = nil
			defer m.receiver.Close()
		} else {
			m.receiver, _ = telemetry.ListenEngine(openclaw.Direct())
			defer m.receiver.Close()
		}
	}
	m.Snapshot.BindDiscovery(m.Startup.Discovery())
	m.configureTelemetry()
	defer m.stopTelemetry()
	defer func() {
		if m.exporter == nil {
			m.Startup.Finish(false, nil)
		} else {
			m.Startup.Finish(false, m.submitSpans)
		}
	}()
	m.resident = acp.NewResident(ctx)
	defer func() { cancel(); m.wg.Wait(); m.resident.Close() }()
	started := time.Now()
	adopted := m.resident.AdoptGateway(ctx, m.Config, m.Snapshot, m.Incoming)
	m.Incoming = nil
	if adopted {
		ms := time.Since(started).Milliseconds()
		m.gatewayReady = &ms
	} else if err := m.readyGateway(); err != nil {
		return err
	}
	m.Startup.Connect()
	first := time.Now().Add(time.Minute)
	delay := time.Second
	for ctx.Err() == nil {
		if m.proof != "" {
			m.attempts++
			if m.attempts > 5 || m.deliveries >= 3 || m.deliveries == 0 && m.attempts > 3 {
				return errors.New("reload registration attempts exhausted")
			}
		}
		dialCtx := ctx
		release := func() {}
		if !first.IsZero() {
			if time.Now().After(first) {
				return errors.New("runner registration timed out")
			}
			dialCtx, release = context.WithDeadline(ctx, first)
		}
		ws, resp, err := dialer.DialContext(dialCtx, m.URL, m.Headers)
		release()
		if resp != nil && resp.Body != nil {
			resp.Body.Close()
		}
		if err == nil {
			ready := m.connection(ws, first)
			if ready {
				m.disconnected = time.Now()
			}
			if m.pending != nil {
				if err := m.applyReload(); err != nil {
					return err
				}
				first = time.Now().Add(time.Minute)
				delay = time.Second
				continue
			}
			if ready {
				first = time.Time{}
				delay = time.Second
			}
		}
		wait := delay
		if !first.IsZero() && time.Until(first) < wait {
			wait = time.Until(first)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(wait):
		}
		delay *= 2
		if delay > 30*time.Second {
			delay = 30 * time.Second
		}
	}
	return ctx.Err()
}

type readyFrame struct {
	SpanRelay  any    `json:"span_relay"`
	Type       string `json:"type"`
	Epoch      *int64 `json:"epoch"`
	Binding    bool   `json:"session_binding"`
	BindingAck bool   `json:"session_binding_ack"`
}
type frame struct {
	Queued          json.RawMessage `json:"queued_ns"`
	TraceState      any             `json:"tracestate"`
	Serving         any             `json:"serving_trace"`
	TraceParent     any             `json:"traceparent"`
	raw             json.RawMessage
	Type            string            `json:"type"`
	Epoch           *int64            `json:"epoch"`
	Session         string            `json:"session_code"`
	Run             string            `json:"run_id"`
	Remote          string            `json:"remote_session_id"`
	RequireExisting bool              `json:"require_existing"`
	Text            string            `json:"text"`
	Model           *string           `json:"session_model"`
	Images          []json.RawMessage `json:"images"`
	After           json.RawMessage   `json:"after"`
	Sequence        int64             `json:"sequence"`
}
type subscriber struct {
	run, known, bound            string
	sent, acked                  int64
	bindingConfirmed             bool
	attempts                     int
	bindingDeadline, ackDeadline time.Time
}
type channel struct {
	*manager
	ws    *websocket.Conn
	ready readyFrame
	subs  map[string]*subscriber
}

func (ch *channel) send(kind string, v object) error {
	v["type"] = kind
	if ch.ready.Epoch != nil {
		v["epoch"] = *ch.ready.Epoch
	}
	if err := ch.ws.SetWriteDeadline(time.Now().Add(10 * time.Second)); err != nil {
		return err
	}
	return ch.ws.WriteJSON(v)
}
func (m *manager) connection(ws *websocket.Conn, first time.Time) bool {
	ctx, cancel := context.WithCancel(m.ctx)
	defer cancel()
	defer ws.Close()
	go func() { <-ctx.Done(); ws.Close() }()
	ws.SetReadLimit(2 << 20)
	ch := &channel{manager: m, ws: ws, subs: map[string]*subscriber{}}
	reg := object{"sandbox_id": m.Sandbox, "ticket": strings.TrimSpace(m.Ticket), "session_multiplex": true, "agent_version": m.Config.Version, "adapter_version": Version, "combined_update": m.PrepareUpgrade != nil && m.Config.Source == "agent_info"}
	m.Startup.Inject(reg)
	if m.gatewayReady != nil {
		reg["gateway_ready_ms"] = *m.gatewayReady
	}
	for k, v := range m.restart {
		reg[k] = v
	}
	if !m.disconnected.IsZero() {
		reg["reconnect_ms"] = time.Since(m.disconnected).Round(time.Millisecond).Milliseconds()
	}
	if m.Config.Persistent() {
		reg["persistent_sessions"] = true
	}
	if m.Refresh != nil {
		reg["credential_refresh"] = true
	}
	if m.proof != "" {
		if m.deliveries%2 == 0 {
			reg["reload_proof"] = m.proof
			if m.failed {
				reg["reload_failed"] = true
			}
		}
		m.deliveries++
	}
	if m.Config.Revision != "" {
		reg["applied_revision"] = m.Config.Revision
		reg["generation"] = m.Config.Generation
	}
	if ch.send("runner.register", reg) != nil {
		return false
	}
	deadline := time.Now().Add(15 * time.Second)
	if !first.IsZero() && first.Before(deadline) {
		deadline = first
	}
	if ws.SetReadDeadline(deadline) != nil {
		return false
	}
	if err := ws.ReadJSON(&ch.ready); err != nil {
		if websocket.IsCloseError(err, websocket.ClosePolicyViolation) {
			m.Startup.RegistrationRejected()
		}
		return false
	}
	if ch.ready.Type != "runner.ready" || ch.ready.Epoch == nil {
		m.Startup.RegistrationRejected()
		return false
	}
	if ws.SetReadDeadline(time.Time{}) != nil {
		return false
	}
	m.mu.Lock()
	m.relay = ch.ready.SpanRelay == true && !m.exporter.Direct()
	if m.relay && len(m.reloadFailure) > 0 && len(m.spans)+len(m.reloadFailure) <= 256 {
		m.spans = append(m.spans, m.reloadFailure...)
		m.notify()
	}
	m.reloadFailure = nil
	m.mu.Unlock()
	m.gatewayReady = nil
	m.restart = nil
	m.disconnected = time.Time{}
	m.Startup.Finish(true, m.submitSpans)
	m.proof = ""
	m.failed = false
	m.attempts = 0
	m.deliveries = 0
	incoming := make(chan frame, 32)
	go func() {
		defer close(incoming)
		for {
			_, raw, err := ws.ReadMessage()
			if err != nil {
				return
			}
			var f frame
			if json.Unmarshal(raw, &f) != nil || f.Epoch == nil || *f.Epoch != *ch.ready.Epoch {
				continue
			}
			if f.Type == "config.reload" || f.Type == "credential.refresh" || f.Type == "adapter.upgrade" {
				f.raw = raw
			}
			select {
			case incoming <- f:
			case <-ctx.Done():
				return
			}
		}
	}()
	heart := time.NewTicker(heartbeat)
	defer heart.Stop()
	var installing <-chan preparedUpgrade
	var staged *preparedUpgrade
	defer func() {
		cancel()
		if installing != nil {
			result := <-installing
			result.discard()
		}
		staged.discard()
	}()
	timer := time.NewTicker(250 * time.Millisecond)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return true
		case result := <-installing:
			installing = nil
			staged = &result
		case f, ok := <-incoming:
			if ok && f.Type == "adapter.upgrade" {
				if installing != nil || staged != nil {
					continue
				}
				var err error
				installing, err = ch.prepare(ctx, f.raw)
				if err != nil {
					return true
				}
				continue
			}
			if ok && f.Type == "credential.refresh" && m.Refresh != nil {
				var update struct {
					Token   string `json:"access_token"`
					Version int64  `json:"version"`
				}
				if json.Unmarshal(f.raw, &update) == nil && update.Version > m.credentialVersion && m.mergeCredential(update.Token, &update.Version) {
					m.Snapshot.UpdateToken(m.token)
					m.Headers = m.Refresh(m.token)
				}
				continue
			}
			if ok && f.Type == "config.reload" && m.Reload != nil && m.Config.Revision != "" {
				change, err := protocol.ParseReload(f.raw, m.Config.Version, m.Config.Generation)
				if err == nil {
					m.pending = change
					m.wg.Wait()
					m.stopTelemetry()
					if m.relay {
						for len(m.spans) > 0 {
							if ch.sendSpans() != nil {
								break
							}
						}
					}
					return true
				}
				continue
			}
			if staged != nil && f.Type == "chat.submit" {
				if ch.status("session.busy", f.Session, f.Run, "") != nil {
					return true
				}
				continue
			}
			if !ok || ch.handle(f) != nil {
				return true
			}
		case <-heart.C:
			if ch.send("runner.heartbeat", object{}) != nil {
				return true
			}
		case <-timer.C:
		case <-m.changed:
		}
		if staged != nil {
			m.mu.Lock()
			idle := len(m.active) == 0
			m.mu.Unlock()
			if idle || staged.err != nil || staged.activate == nil {
				if ch.activate(*staged) != nil {
					return true
				}
				staged = nil
			}
		}
		if ch.pump(time.Now()) != nil || ch.sendSpans() != nil {
			return true
		}
	}
}

// Stop accepting old-generation requests and wait for existing turns before
// switching snapshots. Never re-register an old grant after an access failure.
func (m *manager) applyReload() error {
	change := m.pending
	m.pending = nil
	m.wg.Wait()
	m.stopTelemetry()
	// Pending records are Channel-only. Never export them to the next platform target.
	if m.resident != nil && m.Config.Engine != "openclaw" {
		m.resident.Close()
	}
	if err := m.ctx.Err(); err != nil {
		return err
	}
	next := m.Config
	next.Generation = change.Generation
	next.Revision = change.Revision
	if change.AgentVersion != nil {
		next.Version = *change.AgentVersion
	}
	if !m.mergeCredential(change.AccessToken, change.CredentialVersion) {
		return invalid
	}
	parent, _ := change.TraceParent.(string)
	state, _ := change.TraceState.(string)
	if m.Startup != nil {
		m.Startup = telemetry.NewGeneration(parent, state, next.Engine, "reload", next.Generation)
		m.Startup.Sync()
	}
	snapshot, headers, err := m.Reload(m.Startup.Context(m.ctx), next, m.token)
	snapshot.BindReceiver(m.receiver)
	snapshot.BindDiscovery(m.Startup.Discovery())
	synced := err == nil
	if err == nil && m.resident != nil && next.Engine == "openclaw" {
		snapshot.UpdateToken(m.token)
		started := time.Now()
		err = m.resident.ReloadGateway(m.ctx, next, m.Snapshot, snapshot)
		if err == nil && openclaw.Direct() {
			ms := time.Since(started).Milliseconds()
			m.gatewayReady = &ms
		}
	}
	if err != nil {
		if m.resident != nil && synced {
			m.resident.Close()
		}
		if m.Restore == nil || errors.Is(err, platform.ErrAccessRevoked) || m.ctx.Err() != nil {
			return err
		}
		if m.Startup != nil {
			m.reloadFailure = m.Startup.FinishReload()
			m.Startup = telemetry.NewGeneration(parent, state, m.Config.Engine, "rollback", m.Config.Generation)
			m.Startup.Sync()
		}
		headers, err = m.Restore(m.Startup.Context(m.ctx), m.Config, m.Snapshot, m.token)
		if err != nil {
			return err
		}
		m.failed = true
	} else {
		m.Config = next
		m.Snapshot = snapshot
		m.failed = false
	}
	m.Snapshot.UpdateToken(m.token)
	if m.failed {
		m.Snapshot.BindDiscovery(m.Startup.Discovery())
		if err = m.readyGateway(); err != nil {
			return err
		}
	}
	m.configureTelemetry()
	m.Startup.Connect()
	m.Headers = headers
	m.proof = change.Proof
	return nil
}

// The connection loop is the single writer. Never let a delayed configuration
// frame overwrite a newer credential, even if the frame lacks a version.
func (m *manager) mergeCredential(raw string, version *int64) bool {
	token := strings.TrimSpace(raw)
	if token == "" || strings.ContainsAny(token, "\r\n\x00") {
		return false
	}
	if version != nil {
		if *version <= m.credentialVersion {
			return m.token != ""
		}
		m.credentialVersion = *version
	} else if m.credentialVersion > 0 {
		return m.token != ""
	}
	m.token = token
	return true
}
