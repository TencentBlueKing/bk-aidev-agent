package acp

import (
	"aidev/adapter/internal/isolation"
	"context"
	"crypto/sha256"
	"encoding/json"
	"os/exec"
	"path/filepath"
	"sort"
	"time"

	"aidev/adapter/internal/platform"
)

// The gateway holds the exclusive home lease. ACP viewers are disposable:
// a fresh pipe per turn isolates delayed notifications and cancellation.
type hermesWorker struct {
	key      workerKey
	gateway  *hermesGateway
	runtime  platform.Snapshot
	proxy    *platform.ModelProxy
	identity [32]byte
}

func hermesIdentity(cmd *exec.Cmd, args []string) [32]byte {
	env := append([]string(nil), cmd.Env...)
	sort.Strings(env)
	raw, _ := json.Marshal([]any{args, cmd.Args, cmd.Dir, env})
	return sha256.Sum256(raw)
}
func (w *hermesWorker) close() {
	w.proxy.Park()
	w.gateway.close()
	w.proxy.Close()
}

func (t Turn) acquireHermes(ctx context.Context, work, saved string) (*connection, *platform.ModelProxy, func(bool), error) {
	r := t.Resident
	args := t.Config.ManagedHermes()
	if args == nil {
		r.Close()
		return t.once(ctx, work)
	}
	key := workerKey{t.Config.Identity(), "", work, t.Snapshot.Revision, t.Config.Generation}
	var cmd *exec.Cmd
	if w := r.hermes; w != nil && w.key == key {
		candidate, e := engineCommand(t.Config, w.runtime, work)
		if e == nil && w.identity == hermesIdentity(candidate, args) && w.gateway.ready(ctx) && w.proxy.Resume(t.Snapshot) {
			cmd = candidate
		}
	}
	if cmd == nil {
		r.Close()
		if err := ctx.Err(); err != nil {
			return nil, nil, nil, err
		}
		runtime, p, err := t.Snapshot.StartProxyFor(r.ctx, ctx)
		if err != nil {
			return nil, nil, nil, err
		}
		if p == nil {
			return nil, nil, nil, invalid
		}
		cmd, err = engineCommand(t.Config, runtime, work)
		if err != nil {
			p.Close()
			return nil, nil, nil, err
		}
		gateway, err := launchHermes(ctx, cmd, runtime.Environment["HERMES_HOME"], args)
		if err != nil {
			p.Close()
			return nil, nil, nil, err
		}
		r.hermes = &hermesWorker{key: key, gateway: gateway, runtime: runtime, proxy: p, identity: hermesIdentity(cmd, args)}
	}
	w := r.hermes
	conn, end, err := startWatchedStdio(ctx, t.Shutdown, w.gateway.done, t.Config, cmd)
	if err != nil {
		r.Close()
		return nil, nil, nil, err
	}
	return conn, w.proxy, func(ok bool) {
		idle := w.proxy.Park()
		end()
		if !ok || !idle || r.ctx.Err() != nil {
			r.Close()
		}
	}, nil
}

func (r *Resident) ExportHermes(ctx context.Context) *isolation.Handoff {
	if r == nil || r.hermes == nil || len(r.slot) != 0 {
		return nil
	}
	w := r.hermes
	if !w.gateway.ready(ctx) {
		return nil
	}
	h := w.proxy.HermesTransfer(w.runtime, w.identity)
	if h != nil {
		h.PID = w.gateway.pid
	}
	return h
}

func (r *Resident) adoptHermes(ctx context.Context, c platform.Config, s platform.Snapshot, in *isolation.Handoff) bool {
	l := in.Hermes
	args := c.ManagedHermes()
	if l == nil || in.Stop == nil || args == nil || l.Scope != c.Identity() || l.Generation != c.Generation || in.Root != c.Root || l.Home != filepath.Join(c.StateRoot(), "hermes-runtime") {
		return false
	}
	path := filepath.Join(l.Home, "gateway.sock")
	probe, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	st, e := waitHermes(probe, path, in.PID, in.Done)
	if e != nil {
		return false
	}
	stop := in.Stop
	in.Stop = nil
	g := &hermesGateway{pid: in.PID, path: path, socket: st, done: in.Done, stop: func() { stop() }}
	live, p, e := s.ResumeHermes(r.ctx, ctx, in)
	if e != nil {
		g.close()
		return false
	}
	work, e := c.Workspace(s)
	if e == nil {
		cmd, e := engineCommand(c, live, work)
		if e == nil && hermesIdentity(cmd, args) == l.Command && g.ready(ctx) {
			r.hermes = &hermesWorker{key: workerKey{c.Identity(), "", work, s.Revision, c.Generation}, gateway: g, runtime: live, proxy: p, identity: l.Command}
			return true
		}
	}
	g.close()
	p.Close()
	return false
}
