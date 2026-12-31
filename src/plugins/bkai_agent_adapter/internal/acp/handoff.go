package acp

import (
	"aidev/adapter/internal/telemetry"
	"context"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
)

// A v1 handoff exports the watched file, not the temporary Go profile.
// Never use an inherited directory as a recursive cleanup target.
func compatibleProfile(h *isolation.Handoff, c platform.Config) bool {
	if h == nil || h.Engine != "" || h.Model == nil || !openclaw.Direct() || c.Engine != "openclaw" || !c.Mounted || c.Revision == "" || h.Root != c.Root || !filepath.IsAbs(h.Root) || filepath.Clean(h.Root) != h.Root {
		return false
	}
	dir := filepath.Dir(h.Path)
	if filepath.Dir(dir) != h.Root || !strings.HasPrefix(filepath.Base(dir), "gateway-") || h.Path != filepath.Join(dir, "openclaw.json") {
		return false
	}
	for _, path := range []string{h.Root, dir, h.Path} {
		st, e := os.Lstat(path)
		if e != nil || int(st.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() || st.Mode().Perm()&0022 != 0 {
			return false
		}
		if path == h.Path {
			if !st.Mode().IsRegular() || st.Sys().(*syscall.Stat_t).Nlink != 1 {
				return false
			}
		} else if !st.IsDir() {
			return false
		}
	}
	return true
}

func inheritedEnvironment(env map[string]string) string {
	pairs := make([]string, 0, len(env)+2)
	for k, v := range env {
		if k == "" || strings.ContainsAny(k, "=\x00") || strings.ContainsRune(v, 0) {
			return ""
		}
		pairs = append(pairs, k+"="+v)
	}
	// Python sets these on the ACP viewer rather than the gateway.
	for _, key := range []string{"OPENCLAW_HIDE_BANNER", "OPENCLAW_SUPPRESS_NOTES"} {
		if _, ok := env[key]; !ok {
			pairs = append(pairs, key+"=1")
		}
	}
	return profileEnvironment(pairs)
}

// On any mismatch, retire only the verified child and let ReadyGateway
// perform a cold start. No old authorization is restored from the file.
func (r *Resident) AdoptGateway(ctx context.Context, c platform.Config, s platform.Snapshot, h *isolation.Handoff) bool {
	if h == nil {
		return false
	}
	defer h.Close()
	if h.Engine == "hermes" {
		return r.adoptHermes(ctx, c, s, h)
	}
	if !compatibleProfile(h, c) {
		return false
	}
	work, err := c.Workspace(s)
	if err != nil {
		return false
	}
	process, err := openclaw.Adopt(ctx, h)
	if err != nil {
		return false
	}
	adopted := false
	defer func() {
		if !adopted {
			process.Close()
		}
	}()
	listener := h.Model
	h.Model = nil
	live, p, err := s.StartProxyOn(r.ctx, ctx, listener)
	if err != nil || p == nil {
		return false
	}
	defer func() {
		if !adopted {
			p.Close()
		}
	}()
	cmd, err := engineCommand(c, live, work)
	if err != nil {
		return false
	}
	environment := profileEnvironment(cmd.Env)
	if environment != inheritedEnvironment(h.Environment) || !p.Park() {
		return false
	}
	profile := &gatewayProfile{dir: filepath.Dir(h.Path), environment: environment, inherited: true}
	if err = process.Reload(ctx, func() (bool, error) { return profile.publish(live.Environment["OPENCLAW_CONFIG_PATH"]) }, c.AgentDir(), true); err != nil {
		return false
	}
	r.process, r.proxy, r.gateway = process, p, profile
	r.key = workerKey{c.Identity(), "", work, s.Revision, c.Generation}
	adopted = true
	return true
}

// Called after the last turn drains. Keep the live gateway and original
// listeners owned by this generation until exec actually succeeds.
func (r *Resident) ExportGateway(receiver *telemetry.Receiver) *isolation.Handoff {
	if r == nil || r.gateway == nil || r.process == nil || r.proxy == nil || r.leases != 0 || r.draining {
		return nil
	}
	pid, token := r.process.Identity()
	if pid <= 1 || token == "" {
		return nil
	}
	path := filepath.Join(r.gateway.dir, "openclaw.json")
	env := map[string]string{"OPENCLAW_CONFIG_PATH": path, "OPENCLAW_GATEWAY_TOKEN": token}
	for _, pair := range strings.Split(r.gateway.environment, "\x00") {
		if k, v, ok := strings.Cut(pair, "="); ok {
			env[k] = v
		}
	}
	trace, key := receiver.GatewayListener()
	return &isolation.Handoff{PID: pid, Root: filepath.Dir(r.gateway.dir), Path: path, Port: 18789, Environment: env, Model: r.proxy.GatewayListener(), Trace: trace, TraceToken: key}
}
