package runner

import (
	"encoding/json"
	"time"
)

func (ch *channel) status(kind, session, run, reason string) error {
	fields := object{"session_code": session, "run_id": run}
	if reason != "" {
		fields["error"] = reason
	}
	return ch.send(kind, fields)
}
func (ch *channel) handle(f frame) error {
	if f.Session == "" {
		return nil
	}
	sub := ch.subs[f.Session]
	if f.Type == "session.close" {
		delete(ch.subs, f.Session)
		return nil
	}
	if f.Run == "" {
		return nil
	}
	switch f.Type {
	case "chat.cancel":
		ch.cancelRun(f.Session, f.Run)
		return nil
	case "event.ack":
		if sub != nil && f.Run == sub.run && f.Sequence > sub.acked && f.Sequence <= sub.sent {
			sub.acked = f.Sequence
			sub.ackDeadline = time.Time{}
		}
		return nil
	case "session.bound.ack":
		if sub != nil && f.Run == sub.run && sub.bound != "" && f.Remote == sub.bound {
			sub.bindingConfirmed = true
		}
		return nil
	case "chat.submit", "chat.resume":
	default:
		return nil
	}
	if sub != nil {
		return ch.status("session.busy", f.Session, f.Run, "")
	}
	var after int64
	if len(f.After) > 0 && (string(f.After) == "null" || json.Unmarshal(f.After, &after) != nil || after < 0) {
		return ch.status("session.error", f.Session, f.Run, "ValueError")
	}
	if f.Type == "chat.submit" {
		reason := ch.submit(f)
		if reason == "Busy" {
			return ch.status("session.busy", f.Session, f.Run, "")
		}
		if reason != "" {
			return ch.status("session.error", f.Session, f.Run, reason)
		}
	}
	exists, _, err := ch.Journal.RunState(f.Run, f.Session)
	if err != nil {
		return err
	}
	if !exists {
		return ch.status("session.unknown", f.Session, f.Run, "")
	}
	ch.subs[f.Session] = &subscriber{run: f.Run, known: f.Remote, sent: after, acked: after}
	return nil
}

func (ch *channel) fail(session string, sub *subscriber, reason string) error {
	delete(ch.subs, session)
	return ch.status("session.error", session, sub.run, reason)
}

// Only this loop writes frames. Each subscription has its own bounded window,
// so a missing ack cannot hold up heartbeats or unrelated sessions.
func (ch *channel) pump(now time.Time) error {
	for session, sub := range ch.subs {
		if err := ch.deliver(session, sub, now); err != nil {
			return err
		}
	}
	return nil
}

func (ch *channel) deliver(session string, sub *subscriber, now time.Time) error {
	_, terminal, err := ch.Journal.RunState(sub.run, session)
	if err != nil {
		return err
	}
	batch, err := ch.Journal.Replay(sub.run, sub.sent)
	if err != nil {
		return ch.fail(session, sub, "ValueError")
	}
	if len(batch) == 0 {
		if terminal {
			delete(ch.subs, session)
		}
		return nil
	}
	if ch.ready.Binding {
		remote, err := ch.Journal.RemoteSession(session)
		if err != nil {
			return err
		}
		if remote != "" && remote != sub.known && remote != sub.bound {
			sub.bound = remote
			sub.bindingConfirmed = false
			sub.attempts = 0
			sub.bindingDeadline = time.Time{}
		}
		if sub.bound != "" && !sub.bindingConfirmed && (sub.attempts == 0 || !sub.bindingDeadline.IsZero() && !now.Before(sub.bindingDeadline)) {
			if sub.attempts >= 3 {
				return ch.fail(session, sub, "DeliveryTimeout")
			}
			if err = ch.send("session.bound", object{"session_code": session, "run_id": sub.run, "remote_session_id": sub.bound}); err != nil {
				return err
			}
			sub.bindingConfirmed = !ch.ready.BindingAck
			sub.attempts++
			if sub.attempts > 1 {
				sub.bindingDeadline = now.Add(bindingTimeout)
			}
		}
	}
	for _, e := range batch {
		if e.Sequence-sub.acked > windowSize {
			if sub.ackDeadline.IsZero() {
				sub.ackDeadline = now.Add(deliveryTimeout)
			}
			if !now.Before(sub.ackDeadline) {
				return ch.fail(session, sub, "DeliveryTimeout")
			}
			return nil
		}
		last := e.Event["type"] == "RUN_FINISHED" || e.Event["type"] == "RUN_ERROR"
		if last && sub.bound != "" && !sub.bindingConfirmed {
			if sub.bindingDeadline.IsZero() {
				sub.bindingDeadline = now.Add(bindingTimeout)
			}
			return nil
		}
		if err = ch.send("session.event", object{"session_code": session, "runId": e.Run, "threadId": e.Thread, "sequence": e.Sequence, "eventId": e.ID, "event": e.Event}); err != nil {
			return err
		}
		sub.sent = e.Sequence
		if last {
			delete(ch.subs, session)
			return nil
		}
	}
	return nil
}

// The connection loop is the only consumer. Keep the batch queued until
// WriteJSON succeeds so the next negotiated connection can retry it.
func (ch *channel) sendSpans() error {
	if !ch.relay {
		return nil
	}
	ch.mu.Lock()
	n := len(ch.spans)
	if n > 32 {
		n = 32
	}
	batch := append([]object(nil), ch.spans[:n]...)
	ch.mu.Unlock()
	if n == 0 {
		return nil
	}
	if err := ch.send("runner.spans", object{"spans": batch}); err != nil {
		return err
	}
	ch.mu.Lock()
	ch.spans = ch.spans[n:]
	more := len(ch.spans) > 0
	ch.mu.Unlock()
	if more {
		return ch.notify()
	}
	return nil
}
