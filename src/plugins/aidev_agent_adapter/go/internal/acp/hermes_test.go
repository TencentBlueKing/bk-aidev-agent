package acp

import (
	"context"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"aidev/adapter/internal/platform"
)

func gatewayFixture() int {
	home := os.Getenv("HERMES_HOME")
	if strings.Join(os.Args[1:], " ") == "sessions refresh-prompts" {
		if os.WriteFile(filepath.Join(home, "refreshed"), nil, 0600) != nil {
			return 1
		}
		return 0
	}
	if strings.Join(os.Args[1:], " ") != "gateway run" {
		return 2
	}
	addr := filepath.Join(home, "gateway.sock")
	ln, e := net.Listen("unix", addr)
	if e != nil {
		return 3
	}
	defer ln.Close()
	if os.Chmod(addr, 0600) != nil {
		return 4
	}
	c, e := ln.Accept()
	if e != nil {
		return 5
	}
	var q object
	if json.NewDecoder(c).Decode(&q) != nil || q["verb"] != "status" || q["id"] != float64(1) || q["protocol"] != float64(1) {
		return 6
	}
	pid := os.Getpid()
	if os.Getenv("TEST_GATEWAY_MODE") == "other" {
		pid++
	}
	json.NewEncoder(c).Encode(object{"protocol": 1, "ok": true, "id": 1, "result": object{"answering_pid": pid, "gateway_state": "running"}})
	c.Close()
	if os.Getenv("TEST_GATEWAY_MODE") == "exit" {
		for i := 0; i < 500; i++ {
			if _, e := os.Stat(filepath.Join(home, "stop")); e == nil {
				return 7
			}
			time.Sleep(10 * time.Millisecond)
		}
	}
	time.Sleep(15 * time.Second)
	return 8
}

func hermesSetup(t *testing.T, mode string) (platform.Config, platform.Snapshot) {
	t.Helper()
	home := t.TempDir()
	exe, e := os.Executable()
	if e != nil {
		t.Fatal(e)
	}
	t.Setenv("AIDEV_HERMES_MANAGED_GATEWAY", "")
	c := platform.Config{Engine: "hermes", Root: home, Command: []string{exe}, HermesGateway: []string{exe, "gateway", "run"}, EngineEnv: map[string]string{"ACP_TEST_PEER": "yes", "TEST_GATEWAY_MODE": mode}}
	return c, platform.Snapshot{Environment: map[string]string{"HERMES_HOME": home}}
}
func TestHermesGateway(t *testing.T) {
	c, s := hermesSetup(t, "ok")
	if e := os.WriteFile(filepath.Join(c.Root, "state.db"), nil, 0600); e != nil {
		t.Fatal(e)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	conn, stop, e := start(ctx, nil, c, s, c.Root)
	if e != nil {
		t.Fatal(e)
	}
	defer stop()
	if _, e = os.Stat(filepath.Join(c.Root, "refreshed")); e != nil {
		t.Fatal("missing prompt refresh")
	}
	if _, e = conn.call("initialize", object{}, nil); e != nil {
		t.Fatal(e)
	}
}
func TestHermesWrongPID(t *testing.T) {
	c, s := hermesSetup(t, "other")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, stop, e := start(ctx, nil, c, s, c.Root)
	if e == nil {
		stop()
		t.Fatal("attached to foreign gateway")
	}
	if e != invalid {
		t.Fatal("did not verify PID")
	}
}
func TestHermesExit(t *testing.T) {
	c, s := hermesSetup(t, "exit")
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	conn, stop, e := start(ctx, make(chan struct{}), c, s, c.Root)
	if e != nil {
		t.Fatal(e)
	}
	defer stop()
	if _, e = conn.call("initialize", object{}, nil); e != nil {
		t.Fatal(e)
	}
	if e = os.WriteFile(filepath.Join(c.Root, "stop"), nil, 0600); e != nil {
		t.Fatal(e)
	}
	if _, e = conn.call("session/prompt", object{"sessionId": "sid", "prompt": []object{{"text": "timeout"}}}, nil); e == nil || ctx.Err() != nil {
		t.Fatal("ACP outlived gateway")
	}
}
func TestHermesUnsafeSocket(t *testing.T) {
	path := filepath.Join(t.TempDir(), "sock")
	ln, e := net.Listen("unix", path)
	if e != nil {
		t.Fatal(e)
	}
	defer ln.Close()
	if e = os.Chmod(path, 0666); e != nil {
		t.Fatal(e)
	}
	if _, e = hermesStatus(context.Background(), path, os.Getpid()); e != invalid {
		t.Fatal("accepted public socket")
	}
}
func TestHermesManagedCommand(t *testing.T) {
	t.Setenv("AIDEV_HERMES_MANAGED_GATEWAY", "1")
	if strings.Join((platform.Config{Engine: "hermes"}).ManagedHermes(), " ") != "hermes gateway run --quiet --no-supervise --external-supervisor" {
		t.Fatal("wrong command")
	}
}

func TestHermesReplacement(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "sock")
	ln, e := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if e != nil {
		t.Fatal(e)
	}
	ln.SetUnlinkOnClose(false)
	old, e := os.Lstat(path)
	if e != nil {
		t.Fatal(e)
	}
	ln.Close()
	if e = os.Rename(path, path+".old"); e != nil {
		t.Fatal(e)
	}
	replacement, e := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if e != nil {
		t.Fatal(e)
	}
	replacement.SetUnlinkOnClose(false)
	replacement.Close()
	g := hermesGateway{path: path, socket: old, stop: func() {}}
	if g.ready(context.Background()) {
		t.Fatal("adopted replacement")
	}
	g.close()
	if _, e = os.Lstat(path); e != nil {
		t.Fatal("removed foreign socket")
	}
}
func TestHermesQueueCancellation(t *testing.T) {
	r := NewResident(context.Background())
	r.slot <- struct{}{}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	tr := Turn{Config: platform.Config{Engine: "hermes", HermesGateway: []string{"unavailable"}}, Resident: r}
	_, _, _, err := tr.acquire(ctx, "", "")
	if err != context.DeadlineExceeded || len(r.slot) != 1 {
		t.Fatal("lost active turn")
	}
}

func TestHermesRefusedSocketRecovery(t *testing.T) {
	t.Setenv("TMPDIR", "/tmp") // Keep the fixture within sockaddr_un.sun_path.
	c, s := hermesSetup(t, "ok")
	path := filepath.Join(c.Root, "gateway.sock")
	ln, e := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if e != nil {
		t.Fatal(e)
	}
	ln.SetUnlinkOnClose(false)
	ln.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	_, stop, e := start(ctx, nil, c, s, c.Root)
	if e != nil {
		t.Fatal(e)
	}
	stop()
}
