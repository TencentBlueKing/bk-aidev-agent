// Package acp runs standalone stdio ACP turns and persists AG-UI events.
package acp

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/telemetry"
)

type object = map[string]any

var invalid = errors.New("invalid ACP response")
var mappingFailed = errors.New("event mapping failed")

type connection struct {
	editContext           context.Context
	editRoot, editSession string
	usedEdits             map[string]bool
	piCurrent             string
	gateway               *openclaw.Client
	writeMu               sync.Mutex
	prompting             chan string
	input                 *json.Encoder
	output                *bufio.Scanner
	id                    int
}

func (c *connection) send(v object) error {
	c.writeMu.Lock()
	defer c.writeMu.Unlock()
	return c.input.Encode(v)
}

func (c *connection) call(method string, params object, update func(object) error) (object, error) {
	c.id++
	if err := c.send(object{"jsonrpc": "2.0", "id": c.id, "method": method, "params": params}); err != nil {
		return nil, err
	}
	if method == "session/prompt" {
		c.prompting <- params["sessionId"].(string)
	}
	for c.output.Scan() {
		var frame struct {
			Version string          `json:"jsonrpc"`
			Method  string          `json:"method"`
			ID      json.RawMessage `json:"id"`
			Params  object          `json:"params"`
			Result  object          `json:"result"`
			Error   json.RawMessage `json:"error"`
		}
		d := json.NewDecoder(bytes.NewReader(c.output.Bytes()))
		d.UseNumber()
		if d.Decode(&frame) != nil || frame.Version != "2.0" || d.Decode(new(any)) != io.EOF {
			return nil, invalid
		}
		if frame.Method == "" {
			if string(frame.ID) != fmt.Sprint(c.id) || frame.Error != nil || frame.Result == nil {
				return nil, invalid
			}
			return frame.Result, nil
		}
		if frame.ID != nil {
			reply := object{"jsonrpc": "2.0", "id": frame.ID}
			if frame.Method == "session/request_permission" {
				outcome := object{"outcome": "cancelled"}
				if option := c.editOption(frame.Params); option != "" {
					outcome = object{"outcome": "selected", "optionId": option}
				}
				reply["result"] = object{"outcome": outcome}
			} else {
				reply["error"] = object{"code": -32601, "message": "Method not found"}
			}
			if err := c.send(reply); err != nil {
				return nil, err
			}
			continue
		}
		if frame.Method == "session/update" && update != nil && frame.Params["sessionId"] == params["sessionId"] {
			u, ok := frame.Params["update"].(object)
			if !ok {
				return nil, mappingFailed
			}
			if err := update(u); err != nil {
				return nil, err
			}
		}
	}
	if err := c.output.Err(); err != nil {
		return nil, err
	}
	return nil, io.ErrUnexpectedEOF
}

func start(ctx context.Context, shutdown <-chan struct{}, c platform.Config, s platform.Snapshot, work string) (*connection, func(), error) {
	cmd, err := engineCommand(c, s, work)
	if err != nil {
		return nil, nil, err
	}
	if c.Engine == "openclaw" {
		gateway, stop, e := openclaw.Start(ctx, cmd.Env, work, s.Environment["OPENCLAW_GATEWAY_TOKEN"], c.Mounted && !c.Ephemeral)
		if e != nil {
			return nil, nil, e
		}
		if gateway != nil {
			return &connection{gateway: gateway}, stop, nil
		}
		conn, closeACP, e := startStdio(ctx, shutdown, c, cmd)
		if e != nil {
			stop()
			return nil, nil, e
		}
		return conn, func() { closeACP(); stop() }, nil
	}
	if gateway := c.ManagedHermes(); gateway != nil {
		return startHermes(ctx, shutdown, c, cmd, s.Environment["HERMES_HOME"], gateway)
	}
	if c.Engine == "hermes" {
		return startHermesViewer(ctx, shutdown, c, cmd, s.Environment["HERMES_HOME"])
	}
	return startStdio(ctx, shutdown, c, cmd)
}
func engineCommand(c platform.Config, s platform.Snapshot, work string) (*exec.Cmd, error) {
	args := c.Command
	if c.Engine == "pi" {
		var e error
		args, e = piCommand(c, s)
		if e != nil {
			return nil, e
		}
	} else if c.Engine == "openclaw" {
		args = []string{"openclaw", "acp"}
	} else if len(args) == 0 {
		args = []string{c.Engine, "acp"}
	}
	home := filepath.Join(c.Root, "engine-home")
	if err := os.Mkdir(home, 0700); err != nil && !os.IsExist(err) {
		return nil, err
	}
	if st, err := os.Lstat(home); err != nil || !st.IsDir() {
		return nil, invalid
	}
	if c.Mounted {
		if err := isolation.Writable(home); err != nil {
			return nil, err
		}
	}
	cmd := exec.Command(args[0], args[1:]...)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Dir = work
	env := map[string]string{"PATH": os.Getenv("PATH")}
	for _, key := range []string{"NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"} {
		if v, ok := os.LookupEnv(key); ok {
			env[key] = v
		}
	}
	if c.Engine == "opencode" {
		for _, key := range []string{"OPENCODE_DISABLE_MODELS_FETCH", "OPENCODE_DISABLE_AUTOUPDATE", "OPENCODE_DISABLE_LSP_DOWNLOAD", "DO_NOT_TRACK"} {
			env[key] = "1"
		}
	}
	if c.Engine == "pi" {
		if v := os.Getenv("AIDEV_PI_MCP_PLUGIN_DIR"); v != "" {
			env["AIDEV_PI_MCP_PLUGIN_DIR"] = v
		}
	}
	if c.Engine == "pi" {
		env["PI_OFFLINE"] = "1"
		env["PI_SKIP_VERSION_CHECK"] = "1"
		env["PI_TELEMETRY"] = "0"
		env["DO_NOT_TRACK"] = "1"
	}
	if c.Engine == "openclaw" {
		for _, key := range []string{"OPENCLAW_SKIP_CRON", "OPENCLAW_DISABLE_BONJOUR", "OPENCLAW_NO_AUTO_UPDATE", "OPENCLAW_SKIP_BROWSER_CONTROL_SERVER", "DO_NOT_TRACK", "CLAWHUB_DISABLE_TELEMETRY", "OPENCLAW_HIDE_BANNER", "OPENCLAW_SUPPRESS_NOTES"} {
			env[key] = "1"
		}

	}
	for k, v := range c.EngineEnv {
		if strings.HasPrefix(k, "AIDEV_STARTUP_") {
			continue
		}
		// A signal-specific override must never redirect the receiver bearer.
		if c.Engine == "openclaw" && s.Environment["OTEL_EXPORTER_OTLP_ENDPOINT"] != "" && strings.HasPrefix(k, "OTEL_EXPORTER_OTLP_") {
			continue
		}
		if c.Engine == "hermes" && (strings.HasPrefix(k, "AIDEV_HERMES_") || k == "HERMES_TUI_GATEWAY_URL") {
			continue
		}
		if c.Engine == "openclaw" && (k == "OPENCLAW_MODEL_KEY" || k == "OPENCLAW_APP_AUTH" || k == "OPENCLAW_GATEWAY_TOKEN") {
			continue
		}
		if c.Engine == "pi" && (k == "AIDEV_PI_BUILTIN_MCP" || k == "AIDEV_PI_MCP_CONFIG" || k == "AIDEV_PI_TOOL_REGISTRY_URL") {
			continue
		}
		if (c.PlatformModel || c.HermesModel) && k == "OPENAI_API_KEY" {
			continue
		}
		if k == "" || strings.ContainsAny(k, "=\x00") || k == "AIDEV_ACCESS_TOKEN" || k == "AIDEV_APP_SECRET" || k == "AIDEV_RUNNER_TICKET" || strings.HasPrefix(k, "CHANNEL_RUNNER_") {
			return nil, invalid
		}
		env[k] = v
	}
	for k, v := range s.Environment {
		env[k] = v
	}
	env["HOME"] = home
	for k, v := range env {
		cmd.Env = append(cmd.Env, k+"="+v)
	}
	if c.Mounted {
		if err := isolation.Restrict(cmd); err != nil {
			return nil, err
		}
	}
	return cmd, nil
}
func startStdio(ctx context.Context, shutdown <-chan struct{}, c platform.Config, cmd *exec.Cmd) (*connection, func(), error) {
	return startWatchedStdio(ctx, shutdown, nil, c, cmd)
}
func startWatchedStdio(ctx context.Context, shutdown, gatewayDone <-chan struct{}, c platform.Config, cmd *exec.Cmd) (*connection, func(), error) {
	in, err := cmd.StdinPipe()
	if err != nil {
		return nil, nil, err
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		in.Close()
		return nil, nil, err
	}
	if err = cmd.Start(); err != nil {
		in.Close()
		out.Close()
		return nil, nil, err
	}
	scanner := bufio.NewScanner(out)
	limit := 16 << 20
	if c.Engine == "pi" {
		limit = maxPiLine + 1
	}
	scanner.Buffer(make([]byte, 65536), limit)
	conn := &connection{input: json.NewEncoder(in), output: scanner, prompting: make(chan string, 1)}
	done := make(chan struct{})
	stopped := make(chan struct{})
	go func() {
		defer close(stopped)
		select {
		case <-gatewayDone:
		case <-ctx.Done():
			if ctx.Err() == context.Canceled && shutdown != nil {
				select {
				case session := <-conn.prompting:
					// Only an explicit cancelled stopReason confirms cancellation.
					sent := make(chan struct{})
					go func() {
						defer close(sent)
						if c.Engine == "pi" {
							_ = conn.send(object{"id": "abort", "type": "abort"})
						} else {
							_ = conn.send(object{"jsonrpc": "2.0", "method": "session/cancel", "params": object{"sessionId": session}})
						}
					}()
					defer func() { <-sent }()
					select {
					case <-gatewayDone:
					case <-shutdown:
					case <-done:
					case <-time.After(30 * time.Second):
					}
				default:
				}
			}
		case <-done:
		}
		// Keep the child unreaped until the group has been signalled to prevent PID reuse.
		syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		out.Close()
		in.Close()
	}()
	closeProcess := func() { close(done); <-stopped; cmd.Wait() }
	return conn, closeProcess, nil
}

// Turn is claimed synchronously before it is dispatched. A reconnect can
// subscribe to the durable events without owning the engine process.
type Turn struct {
	Meter                    *telemetry.Meter
	Trace                    *TurnTrace
	Resident                 *Resident
	Images                   []object
	Config                   platform.Config
	Snapshot                 platform.Snapshot
	Journal                  *journal.Journal
	Run, Thread, Text, Model string
	Shutdown                 <-chan struct{}
}

func (t Turn) Claim() (bool, error) {
	c := t.Config
	if !c.Runnable() || c.Mounted && !platform.ValidSession(t.Thread) || t.Text == "" || len(t.Text) > 1<<20 || !utf8.ValidString(t.Text) {
		return false, invalid
	}
	fp, err := t.Snapshot.ModelFingerprint(c.Command, t.Text, t.Model, t.Images...)
	if err != nil {
		return false, err
	}
	if len(t.Images) > 0 || t.Model != "" {
		return t.Journal.Claim(t.Run, t.Thread, fp)
	}
	raw, err := json.Marshal([]any{c.Command, t.Snapshot.Revision, t.Text})
	if err != nil {
		return false, err
	}
	return t.Journal.Claim(t.Run, t.Thread, fp, fmt.Sprintf("%x", sha256.Sum256(raw)))
}

func Chat(ctx context.Context, c platform.Config, s platform.Snapshot, j *journal.Journal, run, thread, text string, after int64, out io.Writer) error {
	if after < 0 {
		return invalid
	}
	t := Turn{Config: c, Snapshot: s, Journal: j, Run: run, Thread: thread, Text: text}
	created, err := t.Claim()
	if err != nil {
		return err
	}
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	flush := func() error {
		for {
			batch, err := j.Replay(run, after)
			if err != nil {
				return err
			}
			for _, e := range batch {
				if err = enc.Encode(e); err != nil {
					return err
				}
				after = e.Sequence
			}
			if len(batch) < 256 {
				return nil
			}
		}
	}
	if !created {
		return flush()
	}
	if err = flush(); err != nil {
		if e := j.Abort(run, "ACP_NOT_DISPATCHED", "ACP request was not dispatched"); e != nil {
			return e
		}
		return err
	}
	t.Meter = telemetry.EngineMeter(c.Engine)
	defer t.Meter.Close()
	if exporter := telemetry.NewGroup(s.TraceTargets(), c.App, false, nil); exporter != nil {
		defer exporter.Close()
		t.Trace = NewTurnTrace("")
		t.Trace.EnableCapture(exporter.Capture())
		defer func() { exporter.Submit(t.Spans()) }()
	}
	return t.Execute(ctx, flush)
}

func (t Turn) Execute(ctx context.Context, flush func() error) error {
	c, s, j, run, thread := t.Config, t.Snapshot, t.Journal, t.Run, t.Thread
	outcome := "error"
	if t.Meter != nil {
		started := time.Now()
		defer func() {
			t.Meter.Record(outcome, time.Since(started))
		}()
	}
	var err error
	persist := c.Engine == "pi" || c.Revision != "" || !c.Ephemeral && c.Version != "draft"
	var saved string
	if persist {
		saved, err = j.RemoteSession(thread)
		if err != nil {
			return err
		}
	}
	previous, err := j.HasThread(thread, run)
	if err != nil {
		return err
	}
	if saved == "" && previous {
		outcome = "unrecoverable"
		if err = j.Abort(run, "SESSION_NOT_RECOVERABLE", "ACP session context cannot be recovered"); err != nil {
			return err
		}
		return flush()
	}
	timeout := c.Timeout
	if timeout <= 0 {
		timeout = 300
	}
	ctx, cancel := context.WithTimeout(ctx, time.Duration(timeout*float64(time.Second)))
	defer cancel()
	defer func() {
		if outcome == "error" && ctx.Err() == context.DeadlineExceeded {
			outcome = "timeout"
		} else if outcome == "error" && ctx.Err() == context.Canceled {
			outcome = "cancelled"
		}
	}()
	dispatched := false
	execute := func() error {
		if err := ctx.Err(); err != nil {
			return err
		}
		work, err := c.Workspace(s)
		if err != nil {
			return err
		}
		sessionDir, err := c.SessionDir(work, thread)
		if err != nil {
			return err
		}
		blocks, code := t.prompt(ctx, sessionDir)
		if code != "" {
			return j.Abort(run, code, "Image attachment unavailable")
		}
		conn, proxy, release, err := t.acquire(ctx, work, saved)
		if err != nil {
			return err
		}
		completed := false
		// A confirmed terminal frame closes the gateway run even if the
		// caller cancelled concurrently. Never reuse on ambiguous transport loss.
		gatewaySettled := false
		defer func() { release(gatewaySettled || completed && ctx.Err() == nil) }()
		if saved != "" {
			other, e := j.BoundToOtherThread(thread, saved)
			if e != nil || other {
				return invalid
			}
		}
		session := saved
		if conn.gateway != nil {
			session, err = conn.gateway.Select(ctx, work, saved)
			if err != nil {
				return err
			}
		} else if c.Engine == "pi" {
			if proxy == nil {
				return invalid
			}
			session, err = conn.piSelect(c.StateRoot(), saved, proxy)
			if err != nil {
				return err
			}
		} else {
			init, err := conn.call("initialize", object{"protocolVersion": 1, "clientCapabilities": object{}}, nil)
			if err != nil || init["protocolVersion"] != json.Number("1") {
				return invalid
			}
			params := object{"cwd": work, "mcpServers": []any{}}

			if saved != "" {
				params["sessionId"] = saved
				params["_meta"] = object{"sessionKey": "acp-bridge:" + saved, "requireExisting": true}
				_, e := conn.call("session/load", params, nil)
				if e != nil {
					return e
				}
				if c.Engine == "hermes" && proxy != nil {
					if e = conn.rebindHermes(session, proxy.HermesModel()); e != nil {
						return e
					}
				}
			} else {
				result, err := conn.call("session/new", params, nil)
				if err != nil {
					return err
				}
				session, _ = result["sessionId"].(string)
				if session == "" || utf8.RuneCountInString(session) > 256 || strings.ContainsAny(session, "\r\n\x00") {
					return invalid
				}
			}
		}
		other, err := j.BoundToOtherThread(thread, session)
		if err != nil || other {
			return invalid
		}
		mapping := ""
		if persist {
			mapping = session
		}
		if err = ctx.Err(); err != nil {
			return err
		}
		// MCP requests run on HTTP goroutines. Serialize journal notifications with
		// ACP updates because the CLI replay cursor and encoder are turn-local.
		var outputMu sync.Mutex
		appendAndFlush := func(events []protocol.Event) error {
			outputMu.Lock()
			defer outputMu.Unlock()
			if e := j.Append(run, events, false); e != nil {
				return e
			}
			t.Trace.captureOutput(events)
			return flush()
		}
		if proxy != nil {
			text, e := proxy.KnowledgePrompt(blocks[0]["text"].(string), func(event protocol.Event) error { return appendAndFlush([]protocol.Event{event}) })
			if e != nil {
				return e
			}
			blocks[0]["text"] = text
		}
		if err = j.MarkDispatched(run, mapping); err != nil {
			return err
		}
		dispatched = true
		parent := t.Trace.carrier()
		if conn.gateway != nil && parent == "" {
			// Even when export is disabled the gateway needs a correlation hint.
			trace, span := randomID(16), randomID(8)
			if trace == "" || span == "" {
				return invalid
			}
			parent = "00-" + trace + "-" + span + "-00"
		}
		if proxy != nil {
			if c.Engine == "pi" {
				proxy.BindTurn(run, t.Trace.carrier(), s.FrameworkPrompt(c, sessionDir))
			} else {
				proxy.BindModel(session, parent, s.FrameworkPrompt(c, sessionDir), t.Model)
			}
		}
		if proxy != nil && t.Trace != nil {
			proxy.BindState(t.Trace.state)
			t.Trace.proxy = proxy
			proxy.ObserveTraffic(t.Trace.addModels, t.Trace.capture)
		}
		mapper := protocol.NewMapper(run, thread)
		var reason, codePi string
		if c.Engine == "pi" {
			reason, codePi, err = conn.piPrompt(ctx, blocks, proxy, mapper, appendAndFlush, t.Trace)
		} else {
			var mapperMu sync.Mutex
			closed := false
			update := func(u object) error {
				mapperMu.Lock()
				defer mapperMu.Unlock()
				if closed {
					return context.Canceled
				}
				if ctx.Err() != nil {
					return nil
				}
				if proxy != nil {
					proxy.RedactReference(u)
				}
				events, err := mapper.Update(u)
				if err != nil {
					return mappingFailed
				}
				if len(events) == 0 {
					return nil
				}
				t.Trace.observeTools(c.Engine, conn.gateway != nil, events)
				return appendAndFlush(events)
			}
			if conn.gateway != nil {
				reason, err = conn.gateway.PromptWithParent(ctx, t.Shutdown, blocks, update, parent)
				if errors.Is(err, openclaw.ErrAttachments) && ctx.Err() == nil {
					var fallback []object
					fallback, code = t.transcribedPrompt(ctx, sessionDir, blocks)
					if code != "" {
						return j.Abort(run, code, "Image attachment unavailable")
					}
					reason, err = conn.gateway.PromptWithParent(ctx, t.Shutdown, fallback, update, parent)
				}
			} else {
				var response object
				params := object{"sessionId": session, "prompt": blocks}
				if parent := t.Trace.carrier(); parent != "" && c.Engine == "openclaw" {
					params["_meta"] = object{"traceparent": parent}
				}
				if c.Engine == "hermes" {
					conn.editContext = ctx
					conn.editSession = session
					conn.usedEdits = map[string]bool{}
					if c.Mounted {
						conn.editRoot = sessionDir
					}
				}
				if c.Engine == "hermes" && proxy != nil {
					proxy.ObserveHermesTools(func(u object) error {
						if e := ctx.Err(); e != nil {
							return e
						}
						if err := update(u); err != nil {
							return err
						}
						return ctx.Err()
					})
				}
				response, err = conn.call("session/prompt", params, update)
				mapperMu.Lock()
				closed = true
				mapperMu.Unlock()
				if c.Engine == "hermes" && proxy != nil {
					proxy.ObserveHermesTools(nil)
				}
				conn.editContext = nil
				if err == nil {
					var ok bool
					reason, ok = response["stopReason"].(string)
					if !ok {
						err = invalid
					}
				}
			}
		}
		if proxy != nil {
			if e := proxy.EndPrompt(); e != nil {
				return e
			}
		}
		// A Pi deadline has its own terminal state. Discard the worker but
		// retain the file binding for validation by the next turn.
		if c.Engine == "pi" && ctx.Err() == context.DeadlineExceeded && !errors.Is(err, mappingFailed) {
			return j.Abort(run, "timeout", "Pi turn timed out")
		}
		if errors.Is(err, openclaw.ErrExecution) && ctx.Err() == nil {
			return j.Abort(run, "ENGINE_EXECUTION_FAILED", "Agent engine reported a failed turn")
		}
		if err != nil {
			return err
		}
		if conn.gateway != nil && ctx.Err() == context.DeadlineExceeded {
			return ctx.Err()
		}
		if conn.gateway != nil && (reason == "cancelled" || (reason == "end_turn" || reason == "max_tokens") && ctx.Err() == context.Canceled) {
			gatewaySettled = true
			outcome = "cancelled"
			return j.Abort(run, "CANCELLED", "OpenClaw execution cancelled")
		}
		if codePi != "" {
			if codePi == "CANCELLED" {
				outcome = "cancelled"
			}
			message := map[string]string{"CANCELLED": "Pi turn aborted", "pi_prompt_rejected": "Pi prompt rejected", "pi_model_error": "Pi model error"}[codePi]
			return j.Abort(run, codePi, message)
		}
		if ctx.Err() != nil {
			if ctx.Err() == context.Canceled && (reason == "cancelled" || (reason == "end_turn" || reason == "max_tokens") && (c.Engine == "pi" || c.Engine == "openclaw")) {
				return j.Abort(run, "CANCELLED", "ACP execution cancelled")
			}
			return ctx.Err()
		}
		tail, err := mapper.Finish(&reason, "")
		if err != nil {
			return mappingFailed
		}
		err = j.Append(run, tail, true)
		completed = err == nil
		if completed {
			outcome = "completed"
			if reason == "cancelled" {
				outcome = "cancelled"
			}
		}
		if t.Trace != nil {
			t.Trace.success = completed && reason != "cancelled"
		}
		return err
	}
	if err = execute(); err != nil {
		code, message := "ACP_NOT_DISPATCHED", "ACP request was not dispatched"
		if c.Engine == "pi" {
			code, message = "PI_NOT_DISPATCHED", "Pi request was not dispatched"
			if errors.Is(err, lostPiSession) {
				outcome = "unrecoverable"
				code, message = "SESSION_NOT_RECOVERABLE", "Pi session context cannot be recovered"
			}
		}
		if errors.Is(err, openclaw.ErrSession) {
			code, message = "SESSION_NOT_RECOVERABLE", "OpenClaw session context cannot be recovered"
		}
		if !dispatched && ctx.Err() == context.Canceled {
			code, message = "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch"
		}
		if dispatched {
			code, message = "EXECUTION_UNKNOWN", "ACP execution interrupted; outcome unknown"
			if c.Engine == "pi" {
				message = "Pi execution interrupted; outcome unknown"
				switch {
				case errors.Is(err, piOversize):
					code, message = "pi_frame_oversized", "Pi RPC output frame exceeded maximum size limit"
				case errors.Is(err, piExited):
					code, message = "pi_exited", "Pi process exited unexpectedly"
				}
			}
			if errors.Is(err, mappingFailed) {
				code = "EVENT_MAPPING_FAILED"
			}
			if persist && c.Engine != "pi" {
				if e := j.ForgetSession(thread); e != nil {
					return e
				}
			}
		}
		if e := j.Abort(run, code, message); e != nil {
			return e
		}
	}
	return flush()
}

// The provider URL includes a new loopback port and capability each turn.
// A matching saved model name alone does not confirm the new endpoint.
func (c *connection) rebindHermes(session, model string) error {
	if model == "" {
		return nil
	}
	target := "custom:bkaidev:" + model
	matches := func(response object) bool {
		options, _ := response["configOptions"].([]any)
		for _, item := range options {
			o, _ := item.(object)
			if o["id"] == "model" {
				return o["currentValue"] == target || o["currentValue"] == model
			}
		}
		return false
	}
	updated, err := c.call("session/set_config_option", object{"sessionId": session, "configId": "model", "value": target}, nil)
	if err != nil || !matches(updated) {
		return invalid
	}
	return nil
}
