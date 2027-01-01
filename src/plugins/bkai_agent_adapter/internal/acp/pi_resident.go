package acp

import (
	"context"

	"aidev/adapter/internal/platform"
)

// Keep at most one idle RPC worker. Simultaneous threads never share pipes,
// extension state, tool credentials or a reference scope.
type piWorker struct {
	key    workerKey
	conn   *connection
	proxy  *platform.ModelProxy
	stop   func()
	cancel context.CancelFunc
	force  chan struct{}
}

func (w *piWorker) close() {
	w.proxy.Close()
	w.stop()
	w.cancel()
}

// The stdio watcher lives as long as the process. Forward only the current
// turn's cancellation and join the forwarding goroutine before parking.
func (w *piWorker) watch(ctx, runner context.Context) func() {
	end, done := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(done)
		select {
		case <-end:
			return
		case <-runner.Done():
			close(w.force)
			w.cancel()
		case <-ctx.Done():
			if ctx.Err() == context.DeadlineExceeded {
				close(w.force)
				w.cancel()
				return
			}
			w.cancel()
			select {
			case <-runner.Done():
				close(w.force)
			case <-end:
			}
		}
	}()
	return func() { close(end); <-done }
}

func (t Turn) acquirePi(ctx context.Context, work, saved string) (*connection, *platform.ModelProxy, func(bool), error) {
	missing := saved != "" && !ExistingPiSession(t.Config.StateRoot(), saved)
	r := t.Resident
	key := workerKey{t.Config.Identity(), t.Thread, work, t.Snapshot.Revision, t.Config.Generation}
	var w *piWorker
	var detach func()
	select {
	case idle := <-r.idlePi:
		if !missing && idle.key == key && saved != "" && idle.proxy.Resume(t.Snapshot) {
			detach = idle.watch(ctx, r.ctx)
			// This matching response also drains trailing agent_settled frames.
			state, err := idle.conn.piCall("get_state", object{})
			if err == nil && state["sessionFile"] == saved && state["isStreaming"] != true {
				w = idle
				w.conn.piCurrent = saved
			} else {
				detach()
			}
		}
		if w == nil {
			idle.close()
		}
	default:
	}
	if missing {
		return nil, nil, nil, lostPiSession
	}
	if w == nil {
		if err := ctx.Err(); err != nil {
			return nil, nil, nil, err
		}
		if err := r.ctx.Err(); err != nil {
			return nil, nil, nil, err
		}
		runtime, p, err := t.Snapshot.StartProxy(r.ctx)
		if err != nil {
			return nil, nil, nil, err
		}
		if p == nil {
			return nil, nil, nil, invalid
		}
		lifetime, cancel := context.WithCancel(r.ctx)
		w = &piWorker{key: key, proxy: p, cancel: cancel, force: make(chan struct{})}
		w.conn, w.stop, err = start(lifetime, w.force, t.Config, runtime, work)
		if err != nil {
			cancel()
			p.Close()
			return nil, nil, nil, err
		}
		detach = w.watch(ctx, r.ctx)
	}
	return w.conn, w.proxy, func(ok bool) {
		detach()
		if ok && ctx.Err() == nil && r.ctx.Err() == nil && w.proxy.Park() {
			select {
			case r.idlePi <- w:
				return
			default:
			}
		}
		w.close()
	}, nil
}
