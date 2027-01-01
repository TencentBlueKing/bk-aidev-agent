package acp

import (
	"context"
	"os"

	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
)

// Resident is owned by one Runner. Gateway reuse is scoped to the active
// configuration. Pi workers retain a thread-specific session.
type Resident struct {
	gateway  *gatewayProfile
	draining bool
	drained  chan struct{}
	leases   int
	ctx      context.Context
	slot     chan struct{}
	idlePi   chan *piWorker
	hermes   *hermesWorker
	process  *openclaw.Process
	proxy    *platform.ModelProxy
	key      workerKey
}
type workerKey struct {
	identity, thread, work, revision string
	generation                       int64
}

func NewResident(ctx context.Context) *Resident {
	return &Resident{ctx: ctx, slot: make(chan struct{}, 1), idlePi: make(chan *piWorker, 1)}
}

// Close is called after draining all turns, before a reload or shutdown.
func (r *Resident) Close() {
	select {
	case w := <-r.idlePi:
		w.close()
	default:
	}
	if r.hermes != nil {
		r.hermes.close()
		r.hermes = nil
	}
	if r.proxy != nil {
		r.proxy.Close()
		r.proxy = nil
	}
	if r.process != nil {
		r.process.Close()
		r.process = nil
	}
	if r.gateway != nil {
		if !r.gateway.inherited {
			os.RemoveAll(r.gateway.dir)
		}
		r.gateway = nil
	}
	r.key = workerKey{}
	if r.drained != nil {
		close(r.drained)
		r.drained = nil
	}
	r.draining = false
}
func (t Turn) acquire(ctx context.Context, work, saved string) (*connection, *platform.ModelProxy, func(bool), error) {
	r := t.Resident
	if r != nil && t.Config.Engine == "pi" {
		return t.acquirePi(ctx, work, saved)
	}
	if r == nil || (t.Config.Engine != "openclaw" && t.Config.Engine != "hermes") {
		return t.once(ctx, work)
	}
	select {
	case r.slot <- struct{}{}:
	case <-r.ctx.Done():
		return nil, nil, nil, r.ctx.Err()
	case <-ctx.Done():
		return nil, nil, nil, ctx.Err()
	}
	unlock := func() { <-r.slot }
	for _, scope := range []context.Context{ctx, r.ctx} {
		if err := scope.Err(); err != nil {
			unlock()
			return nil, nil, nil, err
		}
	}
	if t.Config.Engine == "hermes" {
		conn, p, end, err := t.acquireHermes(ctx, work, saved)
		if err != nil {
			unlock()
			return nil, nil, nil, err
		}
		return conn, p, func(ok bool) { defer unlock(); end(ok) }, nil
	}
	if !openclaw.Direct() {
		r.Close()
		conn, p, end, err := t.once(ctx, work)
		if err != nil {
			unlock()
			return nil, nil, nil, err
		}
		return conn, p, func(ok bool) { defer unlock(); end(ok) }, nil
	}
	key := workerKey{t.Config.Identity(), "", work, t.Snapshot.Revision, t.Config.Generation}
	var client *openclaw.Client
	var err error
	if r.leases > 0 {
		if r.draining {
			done := r.drained
			unlock()
			select {
			case <-done:
				return t.acquire(ctx, work, saved)
			case <-ctx.Done():
				return nil, nil, nil, ctx.Err()
			case <-r.ctx.Done():
				return nil, nil, nil, r.ctx.Err()
			}
		}
		if r.key != key {
			unlock()
			return nil, nil, nil, invalid
		}
		client, err = r.process.Connect(ctx)
		if err != nil {
			unlock()
			return nil, nil, nil, err
		}
	} else if r.process != nil && r.key == key && r.proxy.Resume(t.Snapshot) {
		client, err = r.process.Connect(ctx)
		if err != nil && ctx.Err() != nil {
			r.proxy.Park()
			unlock()
			return nil, nil, nil, ctx.Err()
		}
	}
	// A failed handshake is safe to retry only before dispatch.
	if client == nil {
		r.Close()
		client, err = r.launch(ctx, t, work)
		if err != nil {
			r.Close()
			unlock()
			return nil, nil, nil, err
		}
		r.key = key
	}
	turn := r.proxy.GatewayTurn()
	r.leases++
	unlock()
	return &connection{gateway: client}, turn, func(ok bool) {
		client.Close()
		r.slot <- struct{}{}
		defer unlock()
		r.leases--
		if !ok && !r.draining {
			r.drained = make(chan struct{})
			r.draining = true
		}
		if r.proxy.ReleaseGatewayTurn(turn) {
			if !r.proxy.Park() || r.draining || r.ctx.Err() != nil {
				r.Close()
			}
		}
	}, nil
}

func (r *Resident) launch(ctx context.Context, t Turn, work string) (*openclaw.Client, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	runtime, p, err := t.Snapshot.StartProxy(r.ctx)
	if err != nil {
		return nil, err
	}
	if p == nil {
		return nil, invalid
	}
	r.proxy = p
	cmd, err := engineCommand(t.Config, runtime, work)
	if err != nil {
		return nil, err
	}
	if t.Config.Mounted && t.Config.Revision != "" {
		if err = r.watch(t.Config, cmd.Env, runtime.Environment["OPENCLAW_CONFIG_PATH"]); err != nil {
			return nil, err
		}
	}
	r.process, err = openclaw.Launch(ctx, cmd.Env, work, runtime.Environment["OPENCLAW_GATEWAY_TOKEN"], t.Config.Mounted && !t.Config.Ephemeral)
	if err != nil {
		return nil, err
	}
	return r.process.Connect(ctx)
}

func (t Turn) once(ctx context.Context, work string) (*connection, *platform.ModelProxy, func(bool), error) {
	runtime, p, err := t.Snapshot.StartProxy(ctx)
	if err != nil {
		return nil, nil, nil, err
	}
	conn, stop, err := start(ctx, t.Shutdown, t.Config, runtime, work)
	if err != nil {
		if p != nil {
			p.Close()
		}
		return nil, nil, nil, err
	}
	return conn, p, func(bool) {
		if t.Config.Engine == "hermes" && p != nil {
			p.Park()
			stop()
			p.Close()
			return
		}
		if p != nil {
			p.Close()
		}
		stop()
	}, nil
}
