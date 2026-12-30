package entry

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/runner"
)

const execParent = "00-11111111111111111111111111111111-2222222222222222-01"

func requireExec(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// Run the real Runner and exec path in two copies of this test executable.
// Only the package installer and initial platform sync are replaced.
func runExecPeer(t *testing.T, endpoint string) {
	c, err := Load("")
	requireExec(t, err)
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	requireExec(t, err)
	defer j.Close()
	settings := runner.Settings{Config: c, URL: endpoint, Ticket: "test", Sandbox: "test", Journal: j, Headers: http.Header{"X-Test-Pid": {strconv.Itoa(os.Getpid())}}}
	configureUpgrade(&settings, "")
	executable, err := os.Executable()
	requireExec(t, err)
	if filepath.Base(filepath.Dir(filepath.Dir(filepath.Dir(executable)))) == "aidev-wheel-new" {
		runner.Version = "1.0.1"
		if os.Getenv("AIDEV_STARTUP_TRACEPARENT") != execParent || os.Getenv("AIDEV_STARTUP_TRACESTATE") != "vendor=ok" {
			t.Fatal("restart trace")
		}
		if settings.InitialToken != "rotated" || settings.CredentialVersion != 3 || settings.ReloadProof != "proof" || c.Version != "v2" || c.Generation != 2 {
			t.Fatal("restart state")
		}
	} else {
		runner.Version = "1.0.0"
		_, err = j.Claim("run", "thread", "fingerprint")
		requireExec(t, err)
		requireExec(t, j.Append("run", []protocol.Event{{"type": "RUN_FINISHED"}}, true))
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	requireExec(t, runner.Serve(ctx, settings))
}

func TestRunnerExecRegistersAndResumes(t *testing.T) {
	if endpoint := os.Getenv("ADAPTER_TEST_EXEC_PEER"); endpoint != "" {
		runExecPeer(t, endpoint)
		return
	}
	root, err := filepath.EvalSymlinks(t.TempDir())
	requireExec(t, err)
	self, err := os.Executable()
	requireExec(t, err)
	install := func(dir string) string {
		binary := filepath.Join(root, dir, "aidev_agent_adapter", "_native", "aidev-agent-adapter")
		requireExec(t, os.MkdirAll(filepath.Dir(binary), 0700))
		in, e := os.Open(self)
		requireExec(t, e)
		defer in.Close()
		out, e := os.OpenFile(binary, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0700)
		requireExec(t, e)
		_, e = io.Copy(out, in)
		requireExec(t, out.Close())
		requireExec(t, e)
		return binary
	}
	old := install("aidev-wheel-old")
	install("aidev-wheel-new")
	script := filepath.Join(root, "installer")
	requireExec(t, os.WriteFile(script, []byte("#!/bin/sh\n[ \"$6\" = 1.0.1 ] || exit 1\necho '{\"install_ms\":12,\"verify_ms\":7}'\ncd ../../../aidev-wheel-new && pwd -P\n"), 0700))
	type peer struct {
		ws  *websocket.Conn
		pid string
	}
	peers := make(chan peer, 3)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, e := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if e != nil {
			return
		}
		select {
		case peers <- peer{ws, r.Header.Get("X-Test-Pid")}:
		default:
			ws.Close()
		}
	}))
	defer server.Close()
	c := config{Root: root, Engine: "pi", Version: "v1", Source: "agent_info", Generation: 1, Revision: protocol.PublishedRevision("v1", 1), Agent: "test", App: "app", Tenant: "tenant", Endpoint: "https://unused.invalid", MaxPending: 1, Timeout: 30, Poll: 60}
	profile, err := json.Marshal(c)
	requireExec(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, old, "-test.run=^TestRunnerExecRegistersAndResumes$")
	cmd.Env = []string{"ADAPTER_TEST_EXEC_PEER=ws" + strings.TrimPrefix(server.URL, "http"), "AIDEV_NATIVE_PYTHON=" + script, "AIDEV_ADAPTER_CONFIG=" + string(profile), "AIDEV_ACCESS_TOKEN=initial"}
	requireExec(t, cmd.Start())
	defer func() { cancel(); _ = cmd.Wait() }()
	type frame = map[string]any
	read := func(ws *websocket.Conn, kind string) frame {
		t.Helper()
		var f frame
		requireExec(t, ws.SetReadDeadline(time.Now().Add(5*time.Second)))
		requireExec(t, ws.ReadJSON(&f))
		if f["type"] != kind {
			t.Fatalf("expected %s, got %v", kind, f["type"])
		}
		return f
	}
	accept := func(epoch int, version string) *websocket.Conn {
		t.Helper()
		select {
		case remote := <-peers:
			ws := remote.ws
			if remote.pid != strconv.Itoa(cmd.Process.Pid) {
				ws.Close()
				t.Fatal("unexpected process")
			}
			t.Cleanup(func() { ws.Close() })
			reg := read(ws, "runner.register")
			if reg["adapter_version"] != version || reg["generation"] != float64(epoch) || reg["combined_update"] != true {
				t.Fatal("registration state")
			}
			if epoch == 2 && (reg["exit_ms"] == nil || reg["restart_ms"] == nil) {
				t.Fatal("missing restart timings")
			}
			if epoch == 2 && (reg["reload_proof"] != "proof" || reg["applied_revision"] != protocol.PublishedRevision("v2", 2)) {
				t.Fatal("lost reload confirmation")
			}
			requireExec(t, ws.WriteJSON(frame{"type": "runner.ready", "epoch": epoch}))
			return ws
		case <-ctx.Done():
			t.Fatal("registration timeout")
			return nil
		}
	}
	first := accept(1, "1.0.0")
	change := frame{"traceparent": execParent, "tracestate": "vendor=ok", "generation": 2, "agent_version": "v2", "revision": protocol.PublishedRevision("v2", 2), "proof": "proof", "access_token": "rotated", "credential_version": 3}
	requireExec(t, first.WriteJSON(frame{"type": "adapter.upgrade", "version": "1.0.1", "epoch": 1, "reload": change}))
	if f := read(first, "adapter.prepared"); f["install_ms"] != float64(12) || f["verify_ms"] != float64(7) {
		t.Fatal("missing installer timings")
	}
	next := accept(2, "1.0.1")
	requireExec(t, next.WriteJSON(frame{"type": "chat.resume", "session_code": "thread", "run_id": "run", "epoch": 2, "after": 1}))
	if read(next, "session.event")["sequence"] != float64(2) {
		t.Fatal("journal did not resume")
	}
}
