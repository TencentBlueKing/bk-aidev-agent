package platform_test

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/runner"
)

// Keep the gateway alive across a real exec. All HTTP servers belong to the
// current generation, so stale routes cannot accidentally satisfy a prompt.
func TestHermesGatewayExec(t *testing.T) {
	const pattern = "-test.run=^TestHermesGatewayExec$"
	const rootKey = "ADAPTER_HERMES_EXEC_TEST_ROOT"
	root := os.Getenv(rootKey)
	if root == "" {
		for _, mode := range []string{"same", "changed", "profile"} {
			t.Run(mode, func(t *testing.T) {
				dir, e := os.MkdirTemp("/tmp", "h")
				if e != nil {
					t.Fatal(e)
				}
				defer os.RemoveAll(dir)
				dir, e = filepath.EvalSymlinks(dir)
				if e != nil {
					t.Fatal(e)
				}
				cmd := exec.Command(os.Args[0], pattern, "-test.timeout=25s")
				cmd.Env = append(os.Environ(), rootKey+"="+dir, "ADAPTER_HERMES_TEST_MODE="+mode)
				if out, e := cmd.CombinedOutput(); e != nil {
					t.Fatalf("reexec: %v %s", e, out)
				}
			})
		}
		return
	}
	t.Setenv("AIDEV_ENGINE_UID", "")
	t.Setenv("TMPDIR", root)
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	c, s := platform.RestartHermesFixture(t, root)
	python, e := exec.LookPath("python3")
	if e != nil {
		t.Fatal(e)
	}
	path := filepath.Join(root, "peer")
	// Require a new observer attestation after exec, not just a match on sid.
	peer := strings.Replace(hermesPeer, "  req=urllib.request.Request", `  import socket,time
  scope="gwk_"+"a"*24
  with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sender:
   sender.sendto(json.dumps(["affinity","sid",scope,time.time_ns()]).encode(),os.environ["AIDEV_HERMES_OBSERVER_SOCKET"])
  req=urllib.request.Request`, 1)
	peer = strings.Replace(peer, `"X-AIDev-Hermes-Session":"sid"`, `"X-AIDev-Hermes-Session":scope`, 1)
	c.Command = []string{python, "-I", "-B", "-c", peer}
	c.HermesGateway = []string{path, "gateway", "run"}
	c.Timeout = 8
	r := acp.NewResident(ctx)
	defer r.Close()
	j, e := journal.Open(filepath.Join(root, "journal"), c.Identity())
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	run := func(id string) {
		turn := acp.Turn{Config: c, Snapshot: s, Resident: r, Journal: j, Run: id, Thread: "thread", Text: "question"}
		if ok, e := turn.Claim(); !ok || e != nil {
			t.Fatal("claim", e)
		}
		if e := turn.Execute(ctx, func() error { return nil }); e != nil {
			t.Fatal(e)
		}
		rows, e := j.Replay(id, 0)
		if e != nil || len(rows) == 0 || rows[len(rows)-1].Event["type"] != "RUN_FINISHED" {
			t.Fatal("turn", id)
		}
	}
	in, e := isolation.ReceiveHandoff("box")
	if e != nil {
		t.Fatal(e)
	}
	mode := os.Getenv("ADAPTER_HERMES_TEST_MODE")
	if in == nil {
		if os.Getenv("TEST_OLD_GATEWAY") != "" {
			t.Fatal("lost handoff")
		}
		if e = os.WriteFile(path, []byte("#!"+python+"\n"+hermesGatewayPeer), 0700); e != nil {
			t.Fatal(e)
		}
		run("first")
		h := r.ExportHermes(ctx)
		if h == nil {
			t.Fatal("export")
		}
		pair, release, e := h.Export("box")
		if e != nil {
			t.Fatal(e)
		}
		defer release()
		if mode == "profile" {
			if e = os.WriteFile(filepath.Join(root, "hermes-runtime", "config.yaml"), []byte("{}"), 0600); e != nil {
				t.Fatal(e)
			}
		}
		env := append(os.Environ(), pair, "TEST_OLD_GATEWAY="+strconv.Itoa(h.PID), "TEST_PROXY_ADDR="+h.Model.Addr().String())
		target := os.Args[0]
		if os.Getenv("ADAPTER_TEST_VERSION_PAIR") == "1" {
			if runner.Version != "0.2.92rc1" {
				t.Fatal("unexpected source version")
			}
			target = filepath.Join(filepath.Dir(target), "next.test")
		}
		t.Fatal(syscall.Exec(target, []string{target, pattern, "-test.timeout=25s"}, env))
	}
	defer in.Close()
	if os.Getenv("ADAPTER_TEST_VERSION_PAIR") == "1" && runner.Version != "0.2.92rc2" {
		t.Fatal("replacement did not change version")
	}
	if mode == "changed" {
		c.EngineEnv["TEST_SAME_MODEL"] = "1"
	}
	if r.AdoptGateway(ctx, c, s, in) != (mode == "same") {
		t.Fatal("adoption decision", mode)
	}
	run("second")
	current := r.ExportHermes(ctx)
	if current == nil {
		t.Fatal("no gateway")
	}
	same := strconv.Itoa(current.PID) == os.Getenv("TEST_OLD_GATEWAY")
	if same != (mode == "same") || same && current.Model.Addr().String() != os.Getenv("TEST_PROXY_ADDR") {
		t.Fatal("gateway or listener changed")
	}
	data, e := os.ReadFile(filepath.Join(root, "hermes-runtime", "starts"))
	if e != nil || bytes.Count(data, []byte("start")) != map[bool]int{true: 1, false: 2}[same] {
		t.Fatal("launch count")
	}
}
