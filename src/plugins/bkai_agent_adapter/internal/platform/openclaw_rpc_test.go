package platform_test

import (
	"aidev/adapter/internal/isolation"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"github.com/gorilla/websocket"
)

// The test executable also acts as the managed gateway. Only a child with
// the exact gateway command line enters the fixture.
func TestMain(m *testing.M) {
	if len(os.Args) > 2 && os.Args[1] == "gateway" && os.Getenv("TEST_OPENCLAW_PEER") == "1" {
		if os.Getenv("TEST_REQUIRE_UID") != "" {
			if fmt.Sprint(os.Geteuid()) != os.Getenv("TEST_REQUIRE_UID") || os.Getegid() != 12346 {
				os.Exit(21)
			}
			root := os.Getenv("TEST_AGENT_DIR")
			if _, err := os.ReadFile(filepath.Join(root, "SOUL.md")); err != nil {
				os.Exit(22)
			}
			if _, err := os.ReadFile(filepath.Join(root, "owner.json")); !os.IsPermission(err) {
				os.Exit(23)
			}
			if f, err := os.OpenFile(filepath.Join(root, "openclaw.json"), os.O_WRONLY, 0); err == nil {
				f.Close()
				os.Exit(24)
			}
			if err := os.WriteFile(filepath.Join(os.Getenv("OPENCLAW_STATE_DIR"), "test"), []byte("state"), 0600); err != nil {
				os.Exit(25)
			}
		}
		if os.Args[2] == "recover-lock" {
			if len(os.Args) != 4 || os.Args[3] != "--json" {
				os.Exit(11)
			}
			fmt.Println(`{"present":false}`)
			os.Exit(0)
		}
		os.Exit(gatewayPeer())
	}
	runEngineFixture()
	os.Exit(m.Run())
}
func gatewayPeer() int {
	if strings.Join(os.Args[1:], " ") != "gateway run --bind loopback --port 18789 --auth token" {
		return 3
	}
	token := os.Getenv("OPENCLAW_GATEWAY_TOKEN")
	if len(token) < 32 || os.Getenv("OPENCLAW_APP_AUTH") != "" || os.Getenv("OPENCLAW_MODEL_KEY") != "" || os.Getenv("AIDEV_ACCESS_TOKEN") != "" || os.Getenv("OPENCLAW_SKIP_CHANNELS") != "1" {
		return 4
	}
	cfg, err := os.ReadFile(os.Getenv("OPENCLAW_CONFIG_PATH"))
	if err != nil || bytes.Contains(cfg, []byte(token)) {
		return 5
	}
	if path := os.Getenv("TEST_STARTS"); path != "" {
		f, e := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if e != nil {
			return 7
		}
		_, e = f.WriteString("start\n")
		if f.Close() != nil || e != nil {
			return 8
		}
	}
	// Neither handler can finish unless both prompts are live in this process.
	arrived := make(chan struct{}, 2)
	mux := http.NewServeMux()
	mux.HandleFunc("/readyz", func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(200) })
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		ws, e := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if e != nil {
			return
		}
		defer ws.Close()
		ws.WriteJSON(record{"type": "event", "event": "connect.challenge", "payload": record{"nonce": "nonce"}})
		for {
			var req record
			if ws.ReadJSON(&req) != nil {
				return
			}
			params := req["params"].(record)
			response := record{}
			switch req["method"] {
			case "connect":
				if params["auth"].(record)["token"] != token {
					return
				}
			case "config.get":
				raw, err := os.ReadFile(os.Getenv("OPENCLAW_CONFIG_PATH"))
				if err != nil || !bytes.Contains(raw, []byte(`"mode":"hybrid"`)) || !bytes.Contains(raw, []byte(`"watch":false`)) {
					return
				}
				hash := fmt.Sprintf("%x", sha256.Sum256(raw))
				response["valid"] = true
				response["configRevisionHash"] = hash
				response["appliedConfigHash"] = hash
				if os.Getenv("TEST_RELOAD") == "timeout" {
					response["configRevisionHash"] = "stale"
					response["appliedConfigHash"] = "stale"
				}
			case "skills.status":
				if params["refresh"] != true {
					return
				}
				dir := os.Getenv("TEST_AGENT_DIR")
				if os.Getenv("TEST_RELOAD") == "wrong" {
					dir = "wrong"
				}
				response["workspaceDir"] = dir
				response["skills"] = []any{}
				if os.WriteFile(os.Getenv("TEST_REFRESH"), []byte("ok"), 0600) != nil {
					return
				}
			case "sessions.resolve":
				response["key"] = params["key"]
			case "chat.send":
				if parent, ok := req["traceparent"].(string); !ok || len(parent) != 55 {
					return
				}
				if params["attachments"] != nil {
					ws.WriteJSON(record{"type": "res", "ok": false, "id": req["id"], "error": record{"message": "unsupported attachments"}})
					continue
				}
				text := params["message"].(string)
				if strings.HasSuffix(text, "parallel-a") || strings.HasSuffix(text, "parallel-b") {
					arrived <- struct{}{}
					deadline := time.Now().Add(3 * time.Second)
					for len(arrived) != 2 {
						if time.Now().After(deadline) {
							return
						}
						time.Sleep(5 * time.Millisecond)
					}
					if strings.HasSuffix(text, "parallel-a") {
						ws.WriteJSON(record{"type": "event", "event": "chat", "payload": record{"sessionKey": params["sessionKey"], "runId": params["idempotencyKey"], "state": "aborted"}})
						continue
					}
				}
				if strings.Contains(text, "image-input") && !strings.Contains(text, "recognized-image") {
					return
				}
				if strings.HasSuffix(text, "confirmed-cancel") {
					ws.WriteJSON(record{"type": "event", "event": "chat", "payload": record{"sessionKey": params["sessionKey"], "runId": params["idempotencyKey"], "state": "aborted"}})
					continue
				}
				if strings.HasSuffix(text, "foreign-event") {
					ws.WriteJSON(record{"type": "event", "event": "exec.approval.requested", "payload": record{"sessionKey": "other", "runId": "other-run"}})
				}
				status := "final"
				if strings.HasSuffix(text, "fail") {
					status = "error"
				}
				ws.WriteJSON(record{"type": "event", "event": "chat", "payload": record{"sessionKey": params["sessionKey"], "runId": params["idempotencyKey"], "state": status, "errorMessage": "sensitive-error", "message": record{"content": "response"}}})
				continue
			default:
				return
			}
			ws.WriteJSON(record{"type": "res", "ok": true, "id": req["id"], "payload": response})
		}
	})
	http.ListenAndServe("127.0.0.1:18789", mux)
	return 6
}

func TestManagedOpenClawTurn(t *testing.T) {
	c, s := platform.OpenClawFixture(t)
	exe, e := os.Executable()
	if e != nil {
		t.Fatal(e)
	}
	bin := t.TempDir()
	if e = os.Symlink(exe, filepath.Join(bin, "openclaw")); e != nil {
		t.Fatal(e)
	}
	t.Setenv("PATH", bin)
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "1")
	t.Setenv("AIDEV_ENGINE_UID", "")
	c.EngineEnv["TEST_OPENCLAW_PEER"] = "1"
	j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	var first string
	for _, run := range []string{"hello", "hello", "fail"} {
		var out bytes.Buffer
		if e = acp.Chat(context.Background(), c, s, j, run, "thread", run, 0, &out); e != nil {
			t.Fatal(e)
		}
		if strings.Contains(out.String(), "sensitive-error") {
			t.Fatal("gateway error leaked")
		}
		if run == "hello" {
			if !strings.Contains(out.String(), "RUN_FINISHED") || !strings.Contains(out.String(), "response") {
				t.Fatal("turn failed")
			}
			if first != "" && out.String() != first {
				t.Fatal("replay changed output")
			}
			first = out.String()
		} else if !strings.Contains(out.String(), "ENGINE_EXECUTION_FAILED") {
			t.Fatal("gateway failure not mapped")
		}
	}
	session, e := j.RemoteSession("thread")
	if e != nil || len(session) != 36 {
		t.Fatal("lost session")
	}
	if e = os.WriteFile(filepath.Join(s.Path, "workspace", "img.png"), []byte("x"), 0600); e != nil {
		t.Fatal(e)
	}
	turn := acp.Turn{Journal: j, Config: c, Snapshot: s, Run: "image", Thread: "thread", Text: "image-input", Images: []record{{"path": "img.png", "filename": "img.png", "mime_type": "image/png"}}}
	if ok, e := turn.Claim(); !ok || e != nil {
		t.Fatal("image claim")
	}
	if e = turn.Execute(context.Background(), func() error { return nil }); e != nil {
		t.Fatal(e)
	}
	batch, e := j.Replay("image", 0)
	if e != nil || batch[len(batch)-1].Event["type"] != "RUN_FINISHED" {
		t.Fatal("vision fallback failed")
	}
	if again, e := j.RemoteSession("thread"); e != nil || again != session {
		t.Fatal("restore lost binding")
	}
	var profile record
	raw, e := os.ReadFile(s.Environment["OPENCLAW_CONFIG_PATH"])
	if e != nil || json.Unmarshal(raw, &profile) != nil {
		t.Fatal("snapshot lost")
	}
}

func TestResidentGatewayLifecycle(t *testing.T) {
	c, s := platform.OpenClawFixture(t)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	if err = os.Symlink(exe, filepath.Join(bin, "openclaw")); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("AIDEV_ENGINE_UID", "")
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "1")
	c.EngineEnv["TEST_OPENCLAW_PEER"] = "1"
	starts := filepath.Join(bin, "starts")
	c.EngineEnv["TEST_STARTS"] = starts
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	r := acp.NewResident(context.Background())
	defer r.Close()
	for i := 0; i < 2; i++ {
		if err = r.ReadyGateway(context.Background(), c, s); err != nil {
			t.Fatal(err)
		}
		if raw, e := os.ReadFile(starts); e != nil || string(raw) != "start\n" {
			t.Fatal("gateway was not ready before first turn")
		}
	}
	turn := func(id, thread string, expected int) {
		t.Helper()
		tr := acp.Turn{Resident: r, Journal: j, Config: c, Snapshot: s, Run: id, Thread: thread, Text: id}
		if ok, e := tr.Claim(); e != nil || !ok {
			t.Fatal("claim", id, e)
		}
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		if e := tr.Execute(ctx, func() error { return nil }); e != nil {
			t.Fatal(e)
		}
		batch, e := j.Replay(id, 0)
		want := "RUN_FINISHED"
		if id == "fail" || id == "confirmed-cancel" {
			want = "RUN_ERROR"
		}
		if e != nil || len(batch) == 0 || batch[len(batch)-1].Event["type"] != want {
			t.Fatal("terminal", id)
		}
		raw, e := os.ReadFile(starts)
		if e != nil || string(raw) != strings.Repeat("start\n", expected) {
			t.Fatalf("%s expected %d starts, got %d", id, expected, bytes.Count(raw, []byte("\n")))
		}
	}
	cancelled, cancel := context.WithCancel(context.Background())
	cancel()
	if e := r.ReadyGateway(cancelled, c, s); e != context.Canceled {
		t.Fatal("cancelled readiness", e)
	}
	turn("first", "a", 1)
	turn("second", "a", 1)
	turn("different", "b", 1)
	before, e := j.RemoteSession("b")
	if e != nil || before == "" {
		t.Fatal("missing session")
	}
	turn("confirmed-cancel", "b", 1)
	turn("foreign-event", "b", 1)
	if after, e := j.RemoteSession("b"); e != nil || after != before {
		t.Fatal("session changed on confirmed cancellation")
	}
	turn("fail", "b", 1)
	turn("after-error", "b", 2)
	c.Generation++
	turn("generation", "b", 3)
	s.UpdateToken("rotated")
	turn("credential", "b", 3)
	r.Close()
	r.Close()
	turn("after-reload", "b", 4)
}

func TestMountedGatewayGenerationSwitch(t *testing.T) {
	for _, mode := range []string{"applied", "timeout", "wrong", "env", "unchanged-skills"} {
		t.Run(mode, func(t *testing.T) {
			c, s, next := platform.MountedFixture(t)
			exe, err := os.Executable()
			if err != nil {
				t.Fatal(err)
			}
			bin := t.TempDir()
			if err = os.Symlink(exe, filepath.Join(bin, "openclaw")); err != nil {
				t.Fatal(err)
			}
			t.Setenv("PATH", bin)
			t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
			t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "1")
			if mode == "timeout" {
				t.Setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", "0.25")
			}
			starts, refresh := filepath.Join(bin, "starts"), filepath.Join(bin, "refresh")
			c.EngineEnv["TEST_OPENCLAW_PEER"] = "1"
			c.EngineEnv["TEST_STARTS"] = starts
			c.EngineEnv["TEST_REFRESH"] = refresh
			c.EngineEnv["TEST_AGENT_DIR"] = c.AgentDir()
			c.EngineEnv["TEST_RELOAD"] = mode
			j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
			if err != nil {
				t.Fatal(err)
			}
			defer j.Close()
			ctx := context.Background()
			r := acp.NewResident(ctx)
			defer r.Close()
			turn := func(run string) {
				t.Helper()
				tr := acp.Turn{Resident: r, Journal: j, Config: c, Snapshot: s, Run: run, Thread: "session", Text: run}
				if ok, e := tr.Claim(); e != nil || !ok {
					t.Fatal("claim", e)
				}
				if err := tr.Execute(ctx, func() error { return nil }); err != nil {
					t.Fatal(err)
				}
				batch, e := j.Replay(run, 0)
				if e != nil || len(batch) == 0 || batch[len(batch)-1].Event["type"] != "RUN_FINISHED" {
					t.Fatal("gateway turn failed")
				}
			}
			turn("first")
			old := s
			c, s = next(mode != "unchanged-skills")
			if mode == "env" {
				c.EngineEnv["NEW_SETTING"] = "changed"
			}
			if err = r.ReloadGateway(ctx, c, old, s); err != nil {
				t.Fatal(err)
			}
			turn("second")
			count := 1
			if mode == "wrong" || mode == "timeout" || mode == "env" {
				count = 2
			}
			b, err := os.ReadFile(starts)
			if err != nil || bytes.Count(b, []byte("start\n")) != count {
				t.Fatalf("starts %d expected %d", bytes.Count(b, []byte("start\n")), count)
			}
			_, err = os.Stat(refresh)
			if (err == nil) != (mode == "applied" || mode == "wrong") {
				t.Fatal("unexpected skill refresh")
			}
		})
	}
}

func TestConcurrentGatewaySessions(t *testing.T) {
	c, s := platform.OpenClawFixture(t)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	if err = os.Symlink(exe, filepath.Join(bin, "openclaw")); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("AIDEV_ENGINE_UID", "")
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "1")
	c.EngineEnv["TEST_OPENCLAW_PEER"] = "1"
	starts := filepath.Join(bin, "starts")
	c.EngineEnv["TEST_STARTS"] = starts
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	r := acp.NewResident(context.Background())
	defer r.Close()

	done := make(chan error, 2)
	for _, id := range []string{"parallel-a", "parallel-b"} {
		tr := acp.Turn{Resident: r, Journal: j, Config: c, Snapshot: s, Run: id, Thread: id, Text: id}
		if ok, e := tr.Claim(); !ok || e != nil {
			t.Fatal("claim", e)
		}
		go func(tr acp.Turn) { done <- tr.Execute(context.Background(), func() error { return nil }) }(tr)
	}
	for i := 0; i < 2; i++ {
		if e := <-done; e != nil {
			t.Error(e)
		}
	}
	sessions := map[string]bool{}
	for id, want := range map[string]string{"parallel-a": "RUN_ERROR", "parallel-b": "RUN_FINISHED"} {
		session, e := j.RemoteSession(id)
		if e != nil || session == "" || sessions[session] {
			t.Fatal("lost or shared session", e)
		}
		sessions[session] = true
		batch, e := j.Replay(id, 0)
		if e != nil || len(batch) == 0 || batch[len(batch)-1].Event["type"] != want {
			t.Fatal("wrong terminal", id, e)
		}
		if id == "parallel-a" && batch[len(batch)-1].Event["code"] != "CANCELLED" {
			t.Fatal("not a confirmed cancellation")
		}
	}
	if raw, e := os.ReadFile(starts); e != nil || string(raw) != "start\n" {
		t.Fatal("expected one gateway")
	}
}

func TestAdoptRunningGateway(t *testing.T) {
	for _, mode := range []string{"compatible", "changed", "foreign-path", "rejected"} {
		t.Run(mode, func(t *testing.T) {
			c, s, _ := platform.MountedFixture(t)
			t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
			exe, e := os.Executable()
			if e != nil {
				t.Fatal(e)
			}
			dir, e := os.MkdirTemp(c.Root, "gateway-")
			if e != nil {
				t.Fatal(e)
			}
			path := filepath.Join(dir, "openclaw.json")
			if e = os.WriteFile(path, []byte(`{"gateway":{"reload":{"mode":"hybrid"}},"skills":{"load":{"watch":false}}}`), 0600); e != nil {
				t.Fatal(e)
			}
			c.EngineEnv["TEST_OPENCLAW_PEER"] = "1"
			c.EngineEnv["TEST_AGENT_DIR"] = c.AgentDir()
			c.EngineEnv["TEST_REFRESH"] = filepath.Join(c.Root, "refresh")
			if mode == "rejected" {
				c.EngineEnv["TEST_RELOAD"] = "wrong"
			}
			env := map[string]string{"PATH": os.Getenv("PATH"), "HOME": filepath.Join(c.Root, "engine-home"), "TMPDIR": filepath.Join(c.Root, "openclaw-tmp"), "XDG_CACHE_HOME": filepath.Join(c.Root, "openclaw-cache"), "OPENCLAW_STATE_DIR": filepath.Join(filepath.Dir(c.Root), ".storage", "user", "state"), "OPENCLAW_GATEWAY_TOKEN": strings.Repeat("x", 43), "OPENCLAW_CONFIG_PATH": path}
			for _, k := range []string{"NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"} {
				if v, ok := os.LookupEnv(k); ok {
					env[k] = v
				}
			}
			for _, k := range []string{"OPENCLAW_SKIP_CHANNELS", "OPENCLAW_SKIP_CRON", "OPENCLAW_DISABLE_BONJOUR", "OPENCLAW_NO_AUTO_UPDATE", "OPENCLAW_SKIP_BROWSER_CONTROL_SERVER", "DO_NOT_TRACK", "CLAWHUB_DISABLE_TELEMETRY"} {
				env[k] = "1"
			}
			for k, v := range c.EngineEnv {
				env[k] = v
			}
			cmd := exec.Command(exe, "gateway", "run", "--bind", "loopback", "--port", "18789", "--auth", "token")
			cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
			for k, v := range env {
				cmd.Env = append(cmd.Env, k+"="+v)
			}
			if e = cmd.Start(); e != nil {
				t.Fatal(e)
			}
			owned := false
			defer func() {
				if !owned {
					cmd.Process.Kill()
					cmd.Wait()
				} else {
					cmd.Process.Release()
				}
			}()
			deadline := time.Now().Add(5 * time.Second)
			for {
				conn, err := net.DialTimeout("tcp4", "127.0.0.1:18789", time.Second)
				if err == nil {
					conn.Close()
					break
				}
				if time.Now().After(deadline) {
					t.Fatal("gateway did not start")
				}
				time.Sleep(10 * time.Millisecond)
			}
			ln, e := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
			if e != nil {
				t.Fatal(e)
			}
			addr := ln.Addr().String()
			sock, e := ln.File()
			ln.Close()
			if e != nil {
				t.Fatal(e)
			}
			defer sock.Close()
			fd, e := syscall.Dup(int(sock.Fd()))
			if e != nil {
				t.Fatal(e)
			}
			if mode == "changed" {
				env["EXTRA"] = "unmatched"
			}
			if mode == "foreign-path" {
				path = filepath.Join(c.Root, "openclaw.json")
			}
			wire := record{"owner": os.Getpid(), "sandbox": "box", "listeners": record{"model": fd}, "gateway": record{"root": c.Root, "path": path, "environment": env, "port": 18789, "pid": cmd.Process.Pid}}
			f, e := os.CreateTemp(c.Root, "wire")
			if e != nil {
				t.Fatal(e)
			}
			defer f.Close()
			if os.Remove(f.Name()) != nil || json.NewEncoder(f).Encode(wire) != nil {
				t.Fatal("handoff")
			}
			if _, e = f.Seek(0, 0); e != nil {
				t.Fatal(e)
			}
			anon, e := syscall.Dup(int(f.Fd()))
			if e != nil {
				t.Fatal(e)
			}
			t.Setenv("AIDEV_OPENCLAW_HANDOFF_FD", fmt.Sprint(anon))
			h, e := isolation.ReceiveHandoff("box")
			if e != nil || h == nil {
				t.Fatal("receive", e)
			}
			owned = true
			defer h.Close()
			ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
			defer cancel()
			r := acp.NewResident(ctx)
			defer r.Close()
			if got := r.AdoptGateway(ctx, c, s, h); got != (mode == "compatible") {
				t.Fatal("wrong compatibility", got)
			}
			if mode == "compatible" {
				out := r.ExportGateway(nil)
				if out == nil || out.PID != cmd.Process.Pid || out.Path != path || out.Model.Addr().String() != addr || out.Environment["OPENCLAW_GATEWAY_TOKEN"] != env["OPENCLAW_GATEWAY_TOKEN"] {
					t.Fatal("lost re-export identity")
				}
				_, release, e := out.Export("box")
				if e != nil {
					t.Fatal(e)
				}
				release()
				if _, e = os.Stat(c.EngineEnv["TEST_REFRESH"]); e != nil {
					t.Fatal("skills not acknowledged")
				}
				data, e := os.ReadFile(path)
				if e != nil || !bytes.Contains(data, []byte("http://"+addr+"/mcp/")) {
					t.Fatal("missing inherited endpoint")
				}
				if e = r.ReadyGateway(ctx, c, s); e != nil {
					t.Fatal("gateway not live")
				}
				select {
				case <-h.Done:
					t.Fatal("child restarted")
				default:
				}
			}
			r.Close()
			select {
			case <-h.Done:
			case <-ctx.Done():
				t.Fatal("gateway leaked")
			}
		})
	}
}
