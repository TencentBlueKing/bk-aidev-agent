package runner

import (
	"context"
	"encoding/json"
	"regexp"
	"strings"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
)

// Compare canonical decimal strings by length first. A valid component
// may be longer than uint64 even within the protocol's 32-byte limit.
var releasePattern = regexp.MustCompile(`^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:(a|b|rc)(0|[1-9][0-9]*))?$`)

func releaseParts(v string) []string {
	if len(v) > 32 {
		return nil
	}
	m := releasePattern.FindStringSubmatch(v)
	if m == nil {
		return nil
	}
	m[4] = map[string]string{"a": "0", "b": "1", "rc": "2", "": "3"}[m[4]]
	return m[1:]
}

// Invalid targets require an explicit failure, never a silent downgrade.
func skipUpgrade(current, target string) bool {
	if target == "" || current == target {
		return true
	}
	a, b := releaseParts(current), releaseParts(target)
	if a == nil || b == nil {
		return false
	}
	for i := range a {
		if len(a[i]) != len(b[i]) {
			return len(a[i]) > len(b[i])
		}
		if a[i] != b[i] {
			return a[i] > b[i]
		}
	}
	return true
}

// Activate replaces this process on success. Returning means the old Runner
// must remain available for retries, including when exec fails after prepared.
type Activate func(platform.Config, string, int64, string, *isolation.Handoff) error

type preparedUpgrade struct {
	timing   *UpgradeTiming
	activate Activate
	change   *protocol.Reload
	report   bool
	err      error
}

func failureFields(change *protocol.Reload) object {
	fields := object{}
	if change != nil && change.Generation > 0 {
		fields["generation"] = change.Generation
	}
	return fields
}

func (ch *channel) prepare(ctx context.Context, raw []byte) (<-chan preparedUpgrade, error) {
	var msg struct {
		Parent  any `json:"traceparent"`
		State   any `json:"tracestate"`
		Version json.RawMessage
		Reload  json.RawMessage
		Report  bool `json:"report_upgrade"`
	}
	if json.Unmarshal(raw, &msg) != nil || msg.Version == nil {
		return nil, nil
	}
	var target string
	if json.Unmarshal(msg.Version, &target) == nil && skipUpgrade(Version, target) {
		return nil, nil
	}
	result := preparedUpgrade{report: msg.Report}
	if msg.Reload != nil {
		var nested struct{ Generation int64 }
		_ = json.Unmarshal(msg.Reload, &nested)
		change, err := protocol.ParseReload(msg.Reload, ch.Config.Version, ch.Config.Generation)
		if err != nil || ch.Config.Revision == "" || ch.Config.Source != "agent_info" || strings.ContainsAny(change.Proof, "\x00\r\n") || strings.TrimSpace(change.AccessToken) == "" || strings.ContainsAny(change.AccessToken, "\x00\r\n") {
			return nil, ch.send("adapter.upgrade_failed", failureFields(&protocol.Reload{Generation: nested.Generation}))
		}
		result.change = change
		if v, _ := change.TraceParent.(string); v != "" {
			msg.Parent = v
		}
		if v, _ := change.TraceState.(string); v != "" {
			msg.State = v
		}
	}
	if ch.PrepareUpgrade == nil || releaseParts(target) == nil {
		return nil, ch.send("adapter.upgrade_failed", failureFields(result.change))
	}
	// Continue servicing heartbeats, acknowledgements and credential updates
	// while the private package index and the binary probes are running.
	ready := make(chan preparedUpgrade, 1)
	prepare := ch.PrepareUpgrade
	result.timing = &UpgradeTiming{}
	result.timing.parent, _ = msg.Parent.(string)
	result.timing.state, _ = msg.State.(string)
	ctx = context.WithValue(ctx, timingKey{}, result.timing)
	go func() {
		result.activate, result.err = prepare(ctx, target)
		ready <- result
	}()
	return ready, nil
}

// The connection loop owns a staged wheel until exec succeeds, even if a
// disconnect or a superseding reload prevents activation.
func (u *preparedUpgrade) discard() {
	if u != nil && u.timing != nil && u.timing.Discard != nil {
		u.timing.Discard()
		u.timing.Discard = nil
	}
}
func (ch *channel) activate(result preparedUpgrade) error {
	defer result.discard()
	failed := func() error {
		return ch.send("adapter.upgrade_failed", result.timing.report(failureFields(result.change)))
	}
	if result.err != nil || result.activate == nil {
		return failed()
	}
	next := ch.Config
	// Stage the credential independently. A failed exec does not grant the
	// current generation access to the next generation's token.
	candidate := manager{credentialVersion: ch.credentialVersion, token: ch.token}
	proof := ""
	if change := result.change; change != nil {
		if !candidate.mergeCredential(change.AccessToken, change.CredentialVersion) {
			return failed()
		}
		next.Generation = change.Generation
		next.Revision = change.Revision
		if change.AgentVersion != nil {
			next.Version = *change.AgentVersion
		}
		proof = change.Proof
	}
	ch.wg.Wait()
	if ch.ctx.Err() != nil {
		return ch.ctx.Err()
	}
	// No producers remain. Drain the old generation before exec and
	// recreate its exporters on every return path, including failed exec.
	ch.stopTelemetry()
	defer ch.configureTelemetry()
	if ch.relay {
		for len(ch.spans) > 0 {
			if err := ch.sendSpans(); err != nil {
				return err
			}
		}
	}
	if err := ch.ctx.Err(); err != nil {
		return err
	}
	if result.report || result.change != nil {
		if err := ch.send("adapter.prepared", result.timing.report(failureFields(result.change))); err != nil {
			return err
		}
	}
	if result.timing != nil {
		result.timing.prepared = monotonicNS()
	}
	var transfer *isolation.Handoff
	if result.timing != nil && result.timing.Handoff {
		if ch.Config.Engine == "hermes" && result.timing.HermesHandoff {
			transfer = ch.resident.ExportHermes(ch.ctx)
		} else {
			transfer = ch.resident.ExportGateway(ch.receiver)
		}
	}
	if transfer == nil {
		ch.resident.Close()
	}
	_ = result.activate(next, candidate.token, candidate.credentialVersion, proof, transfer)
	return failed()
}
