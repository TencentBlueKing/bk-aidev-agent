package openclaw

import (
	"context"
	"errors"
	"net"
	"net/http"

	"os/exec"
	"sync"
	"syscall"
	"time"

	"aidev/adapter/internal/isolation"
)

var gatewaySlot = make(chan struct{}, 1)

func Direct() bool { return enabled("AIDEV_OPENCLAW_DIRECT_GATEWAY") }

// The gateway owns a fixed loopback port and a mutable engine state
// directory. Never attach to an existing listener or terminate an unrelated
// process. Serialize starts until the managed process has been reaped.
func Start(ctx context.Context, env []string, work, token string, persistent bool) (*Client, func(), error) {
	return start(ctx, "openclaw", "18789", env, work, token, Direct(), persistent)
}
func start(ctx context.Context, binary, port string, env []string, work, token string, direct, persistent bool) (*Client, func(), error) {
	process, err := launch(ctx, binary, port, env, work, token, persistent)
	if err != nil {
		return nil, nil, err
	}
	if !direct {
		return nil, process.Close, nil
	}
	client, err := process.Connect(ctx)
	if err != nil {
		process.Close()
		return nil, nil, err
	}
	return client, func() { client.Close(); process.Close() }, nil
}

// Process owns the gateway slot until Close. Each turn gets a fresh socket
// so queued events from a previous run cannot reach its successor.
type Process struct {
	pid            int
	address, token string
	done           <-chan struct{}
	once           sync.Once
	stop           func()
}

func (p *Process) Close() { p.once.Do(p.stop) }
func (p *Process) Connect(ctx context.Context) (*Client, error) {
	select {
	case <-p.done:
		return nil, invalid
	default:
	}
	return dial(ctx, p.address, p.token)
}
func Launch(ctx context.Context, env []string, work, token string, persistent bool) (*Process, error) {
	return launch(ctx, "openclaw", "18789", env, work, token, persistent)
}
func launch(ctx context.Context, binary, port string, env []string, work, token string, persistent bool) (*Process, error) {
	select {
	case gatewaySlot <- struct{}{}:
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	release := func() { <-gatewaySlot }
	if ctx.Err() != nil || token == "" {
		release()
		return nil, invalid
	}
	address := net.JoinHostPort("127.0.0.1", port)
	probe, err := net.Listen("tcp4", address)
	if err != nil {
		release()
		return nil, errors.New("OpenClaw gateway port unavailable")
	}
	probe.Close()
	if persistent {
		if err = recoverLock(ctx, binary, env, work); err != nil {
			release()
			return nil, err
		}
	}
	cmd := exec.Command(binary, "gateway", "run", "--bind", "loopback", "--port", port, "--auth", "token")
	cmd.Dir = work
	cmd.Env = env
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err = isolation.Restrict(cmd); err != nil {
		release()
		return nil, err
	}
	if err = cmd.Start(); err != nil {
		release()
		return nil, err
	}
	done, terminate := isolation.Supervise(cmd, 10*time.Second)
	stop := func() { defer release(); terminate() }
	if err = ready(ctx, address, done); err != nil {
		stop()
		return nil, err
	}
	return &Process{pid: cmd.Process.Pid, address: address, token: token, done: done, stop: stop}, nil
}
func ready(ctx context.Context, address string, done <-chan struct{}) error {
	ctx, cancel := context.WithTimeout(ctx, 120*time.Second)
	defer cancel()
	h := &http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	delay := 50 * time.Millisecond
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-done:
			return invalid
		default:
		}
		req, err := http.NewRequestWithContext(ctx, "GET", "http://"+address+"/readyz", nil)
		if err != nil {
			return invalid
		}
		resp, err := h.Do(req)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == 200 {
				select {
				case <-done:
					return invalid
				default:
					return nil
				}
			}
		}
		select {
		case <-done:
			return invalid
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(delay):
		}
		if delay < 200*time.Millisecond {
			delay += delay / 2
			if delay > 200*time.Millisecond {
				delay = 200 * time.Millisecond
			}
		}
	}
}

// Adopt transfers the single gateway slot only after the child has been
// verified by ReceiveHandoff. Credentials are checked on the control socket.
func Adopt(ctx context.Context, h *isolation.Handoff) (*Process, error) {
	if h == nil || h.Stop == nil || h.Port != 18789 || h.Engine != "" {
		return nil, invalid
	}
	token := h.Environment["OPENCLAW_GATEWAY_TOKEN"]
	if len(token) < 32 || len(token) > 256 {
		return nil, invalid
	}
	select {
	case gatewaySlot <- struct{}{}:
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-h.Done:
		return nil, invalid
	}
	stop := h.Stop
	h.Stop = nil
	return &Process{pid: h.PID, address: "127.0.0.1:18789", token: token, done: h.Done, stop: func() { defer func() { <-gatewaySlot }(); stop() }}, nil
}

func (p *Process) Identity() (int, string) {
	select {
	case <-p.done:
		return 0, ""
	default:
		return p.pid, p.token
	}
}
