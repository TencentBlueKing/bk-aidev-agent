package platform

import (
	"context"
	"net/http"
	"regexp"
	"strings"
)

// A direct gateway shares transport and discovery across turns, never the
// model override, workspace prompt, trace observer or journal callback.
type gatewayRequest struct{}
type gatewayBinding struct {
	capture                                     bool
	turn                                        *ModelProxy
	state, session, parent, framework, selected string
	observer                                    func([]object)
	refs                                        *referenceScope
}

func (p *ModelProxy) GatewayTurn() *ModelProxy {
	p.gate.Lock()
	defer p.gate.Unlock()
	if p.turns == nil {
		p.turns = make(map[*ModelProxy]struct{})
	}
	turn := &ModelProxy{route: p.route}
	if p.builtin != nil && p.builtin.refs != nil {
		turn.builtin = &builtinServer{refs: &referenceScope{}}
	}
	p.turns[turn] = struct{}{}
	if len(p.turns) > 1 {
		p.requireHint = true
	}
	return turn
}

// Keep strict attribution until the entire overlapping cohort drains.
// Otherwise an untagged late request could borrow the last turn's identity.
func (p *ModelProxy) ReleaseGatewayTurn(turn *ModelProxy) bool {
	p.gate.Lock()
	defer p.gate.Unlock()
	delete(p.turns, turn)
	for _, cancel := range turn.pendingGateway {
		cancel()
	}
	if len(p.turns) == 0 {
		p.requireHint = false
	}
	return len(p.turns) == 0
}

var gatewayTrace = regexp.MustCompile(`^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$`)

func (p *ModelProxy) bindingLocked() gatewayBinding {
	session, _ := p.session.Load().(string)
	b := gatewayBinding{state: p.state, capture: p.capture, turn: p, session: session, parent: p.parent, framework: p.framework, selected: p.selected, observer: p.observer}
	if p.builtin != nil {
		b.refs = p.builtin.refs
	}
	return b
}

// Called under the listener lock. Wire IDs select a local binding only;
// never forward a client-supplied parent, even for a matching trace.
func (p *ModelProxy) resolveLocked(h http.Header, proof string) gatewayBinding {
	if p.turns == nil {
		b := p.bindingLocked()
		if proof != "" && !p.scope.Matches(b.session, b.parent, proof) {
			return gatewayBinding{}
		}
		return b
	}
	session, trace := "", ""
	for _, key := range []string{"X-AIDev-Runtime-Session", "X-Opencode-Session-Id"} {
		for _, v := range h.Values(key) {
			if v == "" || session != "" && session != v {
				return gatewayBinding{}
			}
			session = v
		}
	}
	if values := h.Values("Traceparent"); len(values) > 0 {
		parts := gatewayTrace.FindStringSubmatch(values[0])
		if len(values) != 1 || parts == nil || strings.Trim(parts[1], "0") == "" || strings.Trim(parts[2], "0") == "" {
			return gatewayBinding{}
		}
		trace = parts[1]
	}
	if session == "" && trace == "" && proof == "" && p.requireHint {
		return gatewayBinding{}
	}
	var found gatewayBinding
	for turn := range p.turns {
		turn.gate.Lock()
		b := turn.bindingLocked()
		turn.gate.Unlock()
		if b.session == "" || session != "" && session != b.session || trace != "" && (len(b.parent) != 55 || b.parent[3:35] != trace) {
			continue
		}
		if proof != "" && !p.scope.Matches(b.session, b.parent, proof) {
			continue
		}
		if found.session != "" {
			return gatewayBinding{}
		}
		found = b
	}
	return found
}

func (p *ModelProxy) requestActive(ctx context.Context) bool {
	if binding, ok := ctx.Value(gatewayRequest{}).(gatewayBinding); ok {
		return binding.session != "" && ctx.Err() == nil && binding.turn.active()
	}
	return p.active()
}
