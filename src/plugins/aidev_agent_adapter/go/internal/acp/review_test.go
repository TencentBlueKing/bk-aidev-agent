package acp

import (
	"aidev/adapter/internal/platform"
	"bufio"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestEngineEnvironmentBoundary(t *testing.T) {
	for _, engine := range []string{"opencode", "pi"} {
		root := t.TempDir()
		t.Setenv("PATH", "/bin:/usr/bin")
		t.Setenv("NODE_EXTRA_CA_CERTS", "custom")
		t.Setenv("AIDEV_PI_MCP_PLUGIN_DIR", "custom-dir")
		t.Setenv("AIDEV_ACCESS_TOKEN", "private")
		c := platform.Config{Root: root, Engine: engine, EngineEnv: map[string]string{"HOME": "/unsafe"}}
		s := platform.Snapshot{Path: root, Environment: map[string]string{"PI_CODING_AGENT_DIR": filepath.Join(root, "pi")}}
		cmd, err := engineCommand(c, s, root)
		if err != nil {
			t.Fatal(err)
		}
		env := map[string]string{}
		for _, item := range cmd.Env {
			k, v, _ := strings.Cut(item, "=")
			env[k] = v
		}
		if env["PATH"] != "/bin:/usr/bin" || env["NODE_EXTRA_CA_CERTS"] != "custom" || env["HOME"] != filepath.Join(root, "engine-home") || env["AIDEV_ACCESS_TOKEN"] != "" {
			t.Fatal(engine)
		}
		if engine == "pi" && env["AIDEV_PI_MCP_PLUGIN_DIR"] != "custom-dir" {
			t.Fatal("plugin")
		}
		if engine == "opencode" && (env["OPENCODE_DISABLE_MODELS_FETCH"] != "1" || env["DO_NOT_TRACK"] != "1" || env["AIDEV_PI_MCP_PLUGIN_DIR"] != "") {
			t.Fatal("offline")
		}
	}
}
func TestPiIgnoresDiagnostics(t *testing.T) {
	c := connection{output: bufio.NewScanner(strings.NewReader("diagnostic\nnull\n[]\n{\"type\":\"agent_end\"}\n"))}
	v, e := c.piRead()
	if e != nil || v["type"] != "agent_end" {
		t.Fatal("lost terminal frame")
	}
	if _, e = c.piRead(); e == nil {
		t.Fatal("ignored EOF")
	}
}

func TestHermesEditScope(t *testing.T) {
	root, e := filepath.EvalSymlinks(t.TempDir())
	if e != nil {
		t.Fatal(e)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	c := connection{editContext: ctx, editRoot: root, editSession: "session", usedEdits: map[string]bool{}}
	path := filepath.Join(root, "note")
	diff := object{"type": "diff", "path": path, "oldText": "a a", "newText": "b a"}
	args := object{"path": path, "old_string": "a", "new_string": "b"}
	call := object{"toolCallId": "edit-approval-1", "kind": "edit", "status": "pending", "rawInput": object{"tool": "patch", "arguments": args}, "content": []any{diff}}
	params := object{"sessionId": "session", "toolCall": call, "options": []any{object{"optionId": "deny", "kind": "reject_once"}, object{"optionId": "allow_once", "kind": "allow_once"}}}
	var input, output strings.Builder
	frames := json.NewEncoder(&output)
	for _, id := range []string{"first", "again"} {
		if e = frames.Encode(object{"jsonrpc": "2.0", "method": "session/request_permission", "params": params, "id": id}); e != nil {
			t.Fatal(e)
		}
	}
	if e = frames.Encode(object{"jsonrpc": "2.0", "id": 1, "result": object{"stopReason": "end_turn"}}); e != nil {
		t.Fatal(e)
	}
	c.input = json.NewEncoder(&input)
	c.output = bufio.NewScanner(strings.NewReader(output.String()))
	c.prompting = make(chan string, 1)
	result, e := c.call("session/prompt", object{"sessionId": "session"}, nil)
	if e != nil || result["stopReason"] != "end_turn" {
		t.Fatal(e)
	}
	replies := json.NewDecoder(strings.NewReader(input.String()))
	if e = replies.Decode(new(object)); e != nil {
		t.Fatal(e)
	}
	for _, want := range []struct{ id, option string }{{"first", "allow_once"}, {"again", "deny"}} {
		var reply struct {
			ID     string
			Result struct {
				Outcome struct{ Outcome, OptionID string }
			}
		}
		if e = replies.Decode(&reply); e != nil || reply.ID != want.id || reply.Result.Outcome.Outcome != "selected" || reply.Result.Outcome.OptionID != want.option {
			t.Fatal("invalid single-use edit reply", e)
		}
	}
	call["toolCallId"] = "edit-approval-3"
	call["rawInput"] = object{"tool": "write_file", "arguments": object{"path": path, "content": "b a"}}
	if c.editOption(params) != "allow_once" {
		t.Fatal("write_file")
	}
	if os.WriteFile(path, []byte("a a"), 0600) != nil || os.Link(path, path+".link") != nil || safeEdit(root, path) {
		t.Fatal("hardlink")
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	call["rawInput"] = object{"tool": "patch", "arguments": args}
	call["toolCallId"] = "edit-approval-2"
	args["replace_all"] = true
	if c.editOption(params) != "deny" {
		t.Fatal("diff mismatch")
	}
	diff["newText"] = "b b"
	if e = os.Symlink(filepath.Join(root, "other"), path); e != nil {
		t.Fatal(e)
	}
	if c.editOption(params) != "deny" || safeEdit(root, root+"/.env") || safeEdit(root, root+"/../other") {
		t.Fatal("unsafe edit")
	}
	cancel()
	if c.editOption(params) != "" {
		t.Fatal("inactive turn")
	}
}

func TestPiCancelWaitsForTerminal(t *testing.T) {
	for _, tc := range []struct{ ack, end, reason, code string }{
		{`"success":true,"data":{}`, "", "", ""},
		{`"success":true,"data":{}`, "{\"type\":\"agent_end\"}", "end_turn", ""},
		{`"success":false`, "", "", "pi_prompt_rejected"},
		{`"success":true,"data":{"disposition":"handled"}`, "", "end_turn", ""},
	} {
		ctx, cancel := context.WithCancel(context.Background())
		cancel()
		input := `{"type":"response","id":"00000000000000000000000000000001",` + tc.ack + "}\n" + tc.end
		c := connection{input: json.NewEncoder(io.Discard), output: bufio.NewScanner(strings.NewReader(input)), prompting: make(chan string, 1)}
		reason, code, e := c.piPrompt(ctx, []object{{"text": "hello"}}, &platform.ModelProxy{}, nil, nil, nil)
		if reason != tc.reason || code != tc.code || (e != nil) != (tc.reason == "" && tc.code == "") {
			t.Fatal("incorrect terminal", reason, code, e)
		}
	}
}

func TestDrainingWaitsForCaller(t *testing.T) {
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	r := NewResident(context.Background())
	r.leases = 1
	r.draining = true
	r.drained = make(chan struct{})
	turn := Turn{Resident: r, Config: platform.Config{Engine: "openclaw"}}
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	_, _, _, err := turn.acquire(ctx, "", "")
	if err != context.DeadlineExceeded || len(r.slot) != 0 || r.leases != 1 || !r.draining {
		t.Fatal("drain failed", err)
	}
}

// Observe entry into the wait select without wall-clock sleeps.
type drainContext struct {
	context.Context
	calls   int
	waiting chan struct{}
}

func (d *drainContext) Done() <-chan struct{} {
	d.calls++
	if d.calls == 2 {
		close(d.waiting)
	}
	return d.Context.Done()
}
func TestDrainedCallerRetries(t *testing.T) {
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	r := NewResident(context.Background())
	r.leases = 1
	r.draining = true
	r.drained = make(chan struct{})
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	probe := &drainContext{Context: ctx, waiting: make(chan struct{})}
	turn := Turn{Resident: r, Config: platform.Config{Engine: "openclaw"}}
	result := make(chan error, 1)
	go func() { _, _, _, e := turn.acquire(probe, "", ""); result <- e }()
	select {
	case <-probe.waiting:
	case <-ctx.Done():
		t.Fatal("not waiting")
	}
	r.slot <- struct{}{}
	r.leases = 0
	r.Close()
	<-r.slot
	// Empty snapshot fails before launch, after reacquiring the slot.
	if e := <-result; e != invalid || probe.calls < 3 || len(r.slot) != 0 {
		t.Fatal("waiter did not retry", e)
	}
}
