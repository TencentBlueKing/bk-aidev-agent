package entry

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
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
	if os.Getenv("AIDEV_NATIVE_CREDENTIAL_VERSION") == "3" {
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
		binary := filepath.Join(root, dir, "aidev-agent-adapter")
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
	old := install("live")
	original, e := os.Stat(old)
	requireExec(t, e)
	target := install("1.0.1")
	data, err := os.ReadFile(target)
	requireExec(t, err)
	requireExec(t, os.WriteFile(target+".sha256", []byte(fmt.Sprintf("%x", sha256.Sum256(data))), 0600))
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
	cmd.Env = []string{"ADAPTER_TEST_EXEC_PEER=ws" + strings.TrimPrefix(server.URL, "http"), "AIDEV_ADAPTER_RELEASES=" + root, "AIDEV_ADAPTER_CONFIG=" + string(profile), "AIDEV_ACCESS_TOKEN=initial"}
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
	if f := read(first, "adapter.prepared"); f["install_ms"] == nil || f["verify_ms"] == nil {
		t.Fatal("missing installer timings")
	}
	next := accept(2, "1.0.1")
	backup, e := os.Stat(old + ".previous")
	requireExec(t, e)
	current, e := os.Stat(old)
	requireExec(t, e)
	leftovers, e := filepath.Glob(filepath.Join(filepath.Dir(old), ".upgrade-*"))
	requireExec(t, e)
	if !os.SameFile(original, backup) || os.SameFile(current, backup) || len(leftovers) != 0 {
		t.Fatal("rollback inode or stage cleanup")
	}
	requireExec(t, next.WriteJSON(frame{"type": "chat.resume", "session_code": "thread", "run_id": "run", "epoch": 2, "after": 1}))
	if read(next, "session.event")["sequence"] != float64(2) {
		t.Fatal("journal did not resume")
	}
}

func TestMain(m *testing.M) {
	if len(os.Args) == 2 && os.Args[1] == "--version" {
		fmt.Println("aidev-agent-adapter 1.0.1")
		return
	}
	os.Exit(m.Run())
}

func TestFailedExecRestoresInode(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "stage")
	requireExec(t, os.Mkdir(dir, 0700))
	live, stage := filepath.Join(root, "live"), filepath.Join(dir, "next")
	requireExec(t, os.WriteFile(live, []byte("old"), 0700))
	requireExec(t, os.WriteFile(stage, []byte("new"), 0700))
	before, e := os.Stat(live)
	requireExec(t, e)
	err := replaceExecutable(live, stage, func() error {
		data, e := os.ReadFile(live)
		requireExec(t, e)
		if string(data) != "new" {
			t.Fatal("stale binary")
		}
		return os.ErrPermission
	})
	after, e := os.Stat(live)
	requireExec(t, e)
	if err != os.ErrPermission || !os.SameFile(before, after) {
		t.Fatal("lost original")
	}
}

func TestReleaseValidation(t *testing.T) {
	root := t.TempDir()
	live := filepath.Join(root, "aidev-agent-adapter")
	source := filepath.Join(root, "1.0.2", filepath.Base(live))
	requireExec(t, os.Mkdir(filepath.Dir(source), 0700))
	data, e := os.ReadFile(os.Args[0])
	requireExec(t, e)
	requireExec(t, os.WriteFile(source, data, 0700))
	for _, digest := range []string{"bad", fmt.Sprintf("%x", sha256.Sum256(data))} {
		requireExec(t, os.WriteFile(source+".sha256", []byte(digest), 0600))
		timing := new(runner.UpgradeTiming)
		_, err := stageRelease(context.Background(), root, "1.0.2", live, timing)
		want := "version mismatch"
		if digest == "bad" {
			want = "checksum mismatch"
		}
		if err == nil || err.Error() != want || timing.Failure != "verify" {
			t.Fatal("accepted invalid release")
		}
		timing.Discard()
	}
}

func TestRejectNonNativeOrLinkedRelease(t *testing.T) {
	root := t.TempDir()
	live := filepath.Join(root, "aidev-agent-adapter")
	source := filepath.Join(root, "1.0.1", filepath.Base(live))
	requireExec(t, os.Mkdir(filepath.Dir(source), 0700))
	data := []byte("#!/bin/sh\necho aidev-agent-adapter 1.0.1\n")
	requireExec(t, os.WriteFile(source, data, 0700))
	requireExec(t, os.WriteFile(source+".sha256", []byte(fmt.Sprintf("%x", sha256.Sum256(data))), 0600))
	timing := new(runner.UpgradeTiming)
	_, err := stageRelease(context.Background(), root, "1.0.1", live, timing)
	if err == nil || err.Error() != "expected native Go executable" {
		t.Fatal("accepted script")
	}
	timing.Discard()
	requireExec(t, os.Rename(source, live))
	requireExec(t, os.Symlink(live, source))
	if _, err = stageRelease(context.Background(), root, "1.0.1", live, new(runner.UpgradeTiming)); err == nil {
		t.Fatal("accepted symlink")
	}
}

func TestUnsafeReleaseInputs(t *testing.T) {
	for _, kind := range []string{"traversal", "writable", "missing", "symlink", "oversize", "writable-digest"} {
		t.Run(kind, func(t *testing.T) {
			root := t.TempDir()
			target := "1.2.3"
			live := filepath.Join(root, "adapter")
			src := filepath.Join(root, target, "adapter")
			sum := src + ".sha256"
			requireExec(t, os.Mkdir(filepath.Dir(src), 0700))
			requireExec(t, os.WriteFile(src, []byte("fixture"), 0700))
			requireExec(t, os.WriteFile(sum, []byte(strings.Repeat("a", 64)), 0600))
			want := "invalid checksum file"
			switch kind {
			case "traversal":
				target = "../1.2.3"
				want = "invalid release"
			case "writable":
				requireExec(t, os.Chmod(src, 0720))
				want = "invalid binary"
			case "missing":
				requireExec(t, os.Remove(sum))
			case "symlink":
				requireExec(t, os.Rename(sum, sum+".real"))
				requireExec(t, os.Symlink(sum+".real", sum))
			case "oversize":
				requireExec(t, os.WriteFile(sum, []byte(strings.Repeat("a", 67)), 0600))
			case "writable-digest":
				requireExec(t, os.Chmod(sum, 0602))
			}
			timing := new(runner.UpgradeTiming)
			_, e := stageRelease(context.Background(), root, target, live, timing)
			if timing.Discard != nil {
				timing.Discard()
			}
			if e == nil || e.Error() != want {
				t.Fatal("unexpected validation", e)
			}
		})
	}
}

func TestLinkFailurePreservesCandidate(t *testing.T) {
	root := t.TempDir()
	stage := filepath.Join(root, "stage")
	requireExec(t, os.WriteFile(stage, []byte("candidate"), 0700))
	e := replaceExecutable(filepath.Join(root, "missing"), stage, func() error { t.Fatal("activated without backup"); return nil })
	if _, ok := e.(*os.LinkError); !ok {
		t.Fatal(e)
	}
	if _, e = os.Stat(stage); e != nil {
		t.Fatal("candidate moved")
	}
}
