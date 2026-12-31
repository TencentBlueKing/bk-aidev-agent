package acp

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/platform"
)

func hermesStatus(ctx context.Context, path string, pid int) (bool, error) {
	st, e := os.Lstat(path)
	if os.IsNotExist(e) {
		return false, nil
	}
	uid, err := isolation.EngineUID()
	if e != nil || err != nil || st.Mode()&os.ModeSocket == 0 || st.Mode().Perm()&0077 != 0 || st.Sys().(*syscall.Stat_t).Uid != uid {
		return false, invalid
	}
	probe, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	sock, e := (&net.Dialer{}).DialContext(probe, "unix", path)
	if e != nil {
		return false, nil
	}
	defer sock.Close()
	deadline, _ := probe.Deadline()
	if e = sock.SetDeadline(deadline); e != nil {
		return false, e
	}
	if e = json.NewEncoder(sock).Encode(object{"protocol": 1, "verb": "status", "id": 1}); e != nil {
		return false, nil
	}
	line, e := bufio.NewReaderSize(sock, 65536).ReadSlice('\n')
	if errors.Is(e, bufio.ErrBufferFull) {
		return false, invalid
	}
	if e != nil {
		return false, nil
	}
	var reply struct {
		OK           bool
		Protocol, ID int
		Result       struct {
			PID   int    `json:"answering_pid"`
			State string `json:"gateway_state"`
		}
	}
	if json.Unmarshal(line, &reply) != nil || !reply.OK || reply.Protocol != 1 || reply.ID != 1 || reply.Result.PID != pid {
		return false, invalid
	}
	return reply.Result.State == "running", nil
}

func waitHermes(ctx context.Context, path string, pid int, done <-chan struct{}) (os.FileInfo, error) {
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	delay := 50 * time.Millisecond
	for {
		select {
		case <-done:
			return nil, invalid
		case <-ctx.Done():
			return nil, ctx.Err()
		default:
		}
		before, _ := os.Lstat(path)
		var ok bool
		var e error
		if before != nil {
			ok, e = hermesStatus(ctx, path, pid)
		}
		if e != nil {
			return nil, e
		}
		if ok {
			after, err := os.Lstat(path)
			if err != nil || !os.SameFile(before, after) {
				return nil, invalid
			}
			select {
			case <-done:
				return nil, invalid
			case <-ctx.Done():
				return nil, ctx.Err()
			default:
				return after, nil
			}
		}
		select {
		case <-done:
			return nil, invalid
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(delay):
		}
		if delay < 200*time.Millisecond {
			delay *= 2
		}
	}
}

func startHermes(ctx context.Context, shutdown <-chan struct{}, c platform.Config, acp *exec.Cmd, home string, args []string) (*connection, func(), error) {
	g, e := launchHermes(ctx, acp, home, args)
	if e != nil {
		return nil, nil, e
	}
	conn, end, e := startWatchedStdio(ctx, shutdown, g.done, c, acp)
	if e != nil {
		g.close()
		return nil, nil, e
	}
	return conn, func() { end(); g.close() }, nil
}

type hermesGateway struct {
	path   string
	socket os.FileInfo
	pid    int
	done   <-chan struct{}
	stop   func()
}

func (g *hermesGateway) ready(ctx context.Context) bool {
	st, e := os.Lstat(g.path)
	if e != nil || !os.SameFile(g.socket, st) {
		return false
	}
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	confirmed, e := waitHermes(ctx, g.path, g.pid, g.done)
	return e == nil && os.SameFile(g.socket, confirmed)
}

func (g *hermesGateway) close() {
	g.stop()
	// Only a socket confirmed by this child's readiness handshake may be
	// reclaimed. The home lock is still held and the child has been reaped.
	st, err := os.Lstat(g.path)
	if err != nil || st.Mode()&os.ModeSocket == 0 || !os.SameFile(st, g.socket) {
		return
	}
	conn, err := net.DialTimeout("unix", g.path, 200*time.Millisecond)
	if err == nil {
		conn.Close()
		return
	}
	if !errors.Is(err, syscall.ECONNREFUSED) {
		return
	}
	if now, e := os.Lstat(g.path); e == nil && os.SameFile(now, g.socket) {
		os.Remove(g.path)
	}
}

func launchHermes(ctx context.Context, acp *exec.Cmd, home string, args []string) (*hermesGateway, error) {
	if home == "" || len(args) == 0 || args[0] == "" {
		return nil, invalid
	}
	socket := filepath.Join(home, "gateway.sock")
	if e := platform.EnsureHermesSocketFree(socket); e != nil {
		return nil, e
	}
	if st, e := os.Lstat(filepath.Join(home, "state.db")); e == nil {
		if !st.Mode().IsRegular() || st.Sys().(*syscall.Stat_t).Nlink != 1 {
			return nil, invalid
		}
		refresh, cancel := context.WithTimeout(ctx, 10*time.Second)
		cmd := exec.Command(args[0], "sessions", "refresh-prompts")
		cmd.Dir, cmd.Env = acp.Dir, acp.Env
		cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
		if e = isolation.Restrict(cmd); e == nil {
			e = isolation.RunGroup(refresh, cmd)
		}
		cancel()
		if e != nil {
			return nil, e
		}
	} else if !os.IsNotExist(e) {
		return nil, e
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	gateway := exec.Command(args[0], args[1:]...)
	gateway.Dir, gateway.Env = acp.Dir, acp.Env
	gateway.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if e := isolation.Restrict(gateway); e != nil {
		return nil, e
	}
	if e := gateway.Start(); e != nil {
		return nil, e
	}
	done, terminate := isolation.Supervise(gateway, 10*time.Second)
	stop := func() { terminate() }
	st, e := waitHermes(ctx, socket, gateway.Process.Pid, done)
	if e != nil {
		stop()
		return nil, e
	}
	return &hermesGateway{path: socket, socket: st, pid: gateway.Process.Pid, done: done, stop: stop}, nil
}

func startHermesViewer(ctx context.Context, shutdown <-chan struct{}, c platform.Config, cmd *exec.Cmd, home string) (*connection, func(), error) {
	if home == "" {
		return nil, nil, invalid
	}
	socket := filepath.Join(home, "gateway.sock")
	if err := platform.EnsureHermesSocketFree(socket); err != nil {
		return nil, nil, err
	}
	conn, stop, err := startStdio(ctx, shutdown, c, cmd)
	if err != nil {
		return nil, nil, err
	}
	return conn, func() {
		stop()
		// Leave the profile and lease in place while the native idle watcher
		// drains the last viewer. A busy daemon blocks reuse on the next start.
		waitHermesIdle(socket, 6*time.Second)
	}, nil
}
func waitHermesIdle(socket string, limit time.Duration) {
	initial, err := os.Lstat(socket)
	if err != nil || initial.Mode()&os.ModeSocket == 0 {
		return
	}
	deadline := time.Now().Add(limit)
	for time.Now().Before(deadline) {
		time.Sleep(50 * time.Millisecond)
		current, err := os.Lstat(socket)
		if err != nil || !os.SameFile(initial, current) {
			return
		}
	}
}
