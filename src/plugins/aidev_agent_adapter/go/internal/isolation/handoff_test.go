package isolation

import (
	"encoding/json"
	"golang.org/x/sys/unix"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"
)

func anonymous(t *testing.T, wire map[string]any, unlink bool) {
	t.Helper()
	f, e := os.CreateTemp(t.TempDir(), "handoff")
	if e != nil {
		t.Fatal(e)
	}
	defer f.Close()
	if unlink {
		if e = os.Remove(f.Name()); e != nil {
			t.Fatal(e)
		}
	}
	if json.NewEncoder(f).Encode(wire) != nil {
		t.Fatal("encode")
	}
	if _, e = f.Seek(0, 0); e != nil {
		t.Fatal(e)
	}
	n, e := syscall.Dup(int(f.Fd()))
	if e != nil {
		t.Fatal(e)
	}
	t.Setenv(handoffFD, strconv.Itoa(n))
	if !unlink {
		t.Cleanup(func() { syscall.Close(n) })
	}
}

func TestHandoffRejectsForeignOwners(t *testing.T) {
	for _, mode := range []string{"owner", "sandbox", "file", "pid", "group"} {
		t.Run(mode, func(t *testing.T) {
			cmd := exec.Command("/bin/sleep", "20")
			if mode != "group" {
				cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
			}
			if e := cmd.Start(); e != nil {
				t.Fatal(e)
			}
			defer func() { cmd.Process.Kill(); cmd.Wait() }()
			child := map[string]any{"pid": cmd.Process.Pid}
			wire := map[string]any{"owner": os.Getpid(), "sandbox": "box", "gateway": child}
			switch mode {
			case "owner":
				wire["owner"] = 1
			case "sandbox":
				wire["sandbox"] = "other"
			case "pid":
				child["pid"] = os.Getpid()
			}
			anonymous(t, wire, mode != "file")
			if h, e := ReceiveHandoff("box"); h != nil || e == nil {
				t.Fatal("accepted invalid owner")
			}
			if cmd.Process.Signal(syscall.Signal(0)) != nil {
				t.Fatal("signalled unrelated child")
			}
		})
	}
}
func TestHandoffReceivesListenersAndChild(t *testing.T) {
	cmd := exec.Command("/bin/sleep", "20")
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if e := cmd.Start(); e != nil {
		t.Fatal(e)
	}
	defer cmd.Process.Release()
	listeners := map[string]int{}
	addresses := map[string]string{}
	for _, key := range []string{"trace", "model"} {
		ln, e := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
		if e != nil {
			t.Fatal(e)
		}
		addresses[key] = ln.Addr().String()
		f, e := ln.File()
		ln.Close()
		if e != nil {
			t.Fatal(e)
		}
		listeners[key], e = syscall.Dup(int(f.Fd()))
		f.Close()
		if e != nil {
			t.Fatal(e)
		}
	}
	anonymous(t, map[string]any{"owner": os.Getpid(), "sandbox": "box", "gateway": map[string]any{"pid": cmd.Process.Pid, "engine": "hermes"}, "listeners": listeners, "trace_token": "12345678901234567890123456789012"}, true)
	h, e := ReceiveHandoff("box")
	if e != nil || h == nil {
		cmd.Process.Kill()
		cmd.Wait()
		t.Fatal(e)
	}
	defer h.Close()
	if h.Engine != "hermes" || h.Model.Addr().String() != addresses["model"] || h.Trace.Addr().String() != addresses["trace"] {
		t.Fatal("listener identity")
	}
	if again, e := ReceiveHandoff("box"); again != nil || e != nil {
		t.Fatal("repeated transfer")
	}
	h.Close()
	for _, addr := range addresses {
		l, e := net.Listen("tcp4", addr)
		if e != nil {
			t.Fatal("listener leaked")
		}
		l.Close()
	}
	if _, e = syscall.Wait4(cmd.Process.Pid, nil, syscall.WNOHANG, nil); e != syscall.ECHILD {
		t.Fatal("child not reaped")
	}
}

func TestHandoffExecRoundTrip(t *testing.T) {
	const phase = "TEST_GATEWAY_REEXEC"
	const pattern = "-test.run=^TestHandoffExecRoundTrip$"
	switch os.Getenv(phase) {
	case "":
		cmd := exec.Command(os.Args[0], pattern)
		cmd.Env = append(os.Environ(), phase+"=prepare")
		if out, e := cmd.CombinedOutput(); e != nil {
			t.Fatalf("peer: %v %s", e, out)
		}
	case "prepare":
		ln, e := net.Listen("tcp4", "127.0.0.1:0")
		if e != nil {
			t.Fatal(e)
		}
		defer ln.Close()
		cmd := exec.Command("/bin/sleep", "20")
		cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
		if e = cmd.Start(); e != nil {
			t.Fatal(e)
		}
		defer func() { cmd.Process.Kill(); cmd.Wait() }()
		h := Handoff{Model: ln, PID: cmd.Process.Pid, Root: "/root", Port: 18789, Environment: map[string]string{"HOME": "/engine"}}
		pair, release, e := h.Export("box")
		if e != nil {
			t.Fatal(e)
		}
		defer release()
		t.Setenv(phase, ln.Addr().String())
		t.Fatal(syscall.Exec(os.Args[0], []string{os.Args[0], pattern}, append(os.Environ(), pair)))
	default:
		h, e := ReceiveHandoff("box")
		if e != nil || h == nil {
			t.Fatal("handoff lost", e)
		}
		defer h.Close()
		if h.Model.Addr().String() != os.Getenv(phase) || h.Port != 18789 || h.Environment["HOME"] != "/engine" {
			t.Fatal("wrong profile")
		}
		conn, e := net.Dial("tcp4", os.Getenv(phase))
		if e != nil {
			t.Fatal(e)
		}
		conn.Close()
	}
}

func TestHandoffFailedExecPreservesNonblocking(t *testing.T) {
	ln, e := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if e != nil {
		t.Fatal(e)
	}
	defer ln.Close()
	dir, e := os.MkdirTemp("/tmp", "observer-")
	if e != nil {
		t.Fatal(e)
	}
	defer os.RemoveAll(dir)
	observer, e := net.ListenUnixgram("unixgram", &net.UnixAddr{Net: "unixgram", Name: filepath.Join(dir, "a")})
	if e != nil {
		t.Fatal(e)
	}
	defer observer.Close()
	h := Handoff{Engine: "hermes", PID: os.Getpid(), Model: ln, Observer: observer, Hermes: &HermesLease{Observer: observer.LocalAddr().String()}}
	for i := 0; i < 2; i++ {
		_, release, e := h.Export("box")
		if e != nil {
			t.Fatal(e)
		}
		release()
		for _, conn := range []syscall.Conn{ln, observer} {
			raw, e := conn.SyscallConn()
			if e != nil {
				t.Fatal(e)
			}
			if e = raw.Control(func(fd uintptr) {
				flags, err := unix.FcntlInt(fd, unix.F_GETFL, 0)
				if err != nil || flags&unix.O_NONBLOCK == 0 {
					t.Error("live socket became blocking")
				}
			}); e != nil {
				t.Fatal(e)
			}
		}
	}
}

func TestHandoffEngineSelection(t *testing.T) {
	if (*Handoff)(nil).ForEngine("hermes") != nil {
		t.Fatal("unexpected handoff")
	}
	for _, tc := range []struct {
		source, target string
		lease, keep    bool
	}{
		{"hermes", "hermes", true, true},
		{"hermes", "hermes", false, false},
		{"hermes", "openclaw", true, false},
		{"", "openclaw", false, true},
		{"", "hermes", false, false},
		{"", "pi", false, false},
		{"unknown", "openclaw", false, false},
	} {
		t.Run(tc.source+"-to-"+tc.target, func(t *testing.T) {
			stops := 0
			h := &Handoff{Engine: tc.source, TraceToken: "old", Stop: func() error { stops++; return nil }}
			if tc.lease {
				h.Hermes = &HermesLease{}
			}
			got := h.ForEngine(tc.target)
			if tc.keep {
				if got != h || stops != 0 || h.TraceToken != "old" {
					t.Fatal("premature retirement")
				}
			} else if got != nil || stops != 1 || h.Hermes != nil || h.TraceToken != "" {
				t.Fatal("incompatible state survived")
			}
			h.Close()
			if stops != 1 {
				t.Fatal("retired more than once")
			}
		})
	}
}
