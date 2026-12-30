package acp

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
)

// The watched path and gateway token live as long as the process. All model
// and MCP bindings in the watched file belong to just one generation.
type gatewayProfile struct {
	inherited        bool
	dir, environment string
	content          []byte
}

func profileEnvironment(env []string) string {
	var stable []string
	for _, pair := range env {
		key, _, _ := strings.Cut(pair, "=")
		if key != "OPENCLAW_GATEWAY_TOKEN" && key != "OPENCLAW_CONFIG_PATH" {
			stable = append(stable, pair)
		}
	}
	sort.Strings(stable)
	return strings.Join(stable, "\x00")
}
func (g *gatewayProfile) publish(source string) (bool, error) {
	raw, err := os.ReadFile(source)
	if err != nil {
		return false, err
	}
	var cfg object
	if json.Unmarshal(raw, &cfg) != nil {
		return false, invalid
	}
	gateway, ok := cfg["gateway"].(object)
	if !ok {
		return false, invalid
	}
	gateway["reload"] = object{"mode": "hybrid"}
	profile := cfg
	for _, key := range []string{"skills", "load"} {
		if cfg[key] == nil {
			cfg[key] = object{}
		}
		cfg, ok = cfg[key].(object)
		if !ok {
			return false, invalid
		}
	}
	cfg["watch"] = false
	content, err := json.Marshal(profile)
	if err != nil {
		return false, err
	}
	if bytes.Equal(content, g.content) {
		return false, nil
	}
	f, err := os.CreateTemp(g.dir, ".next-")
	if err != nil {
		return false, err
	}
	defer os.Remove(f.Name())
	_, err = f.Write(content)
	closeErr := f.Close()
	if err != nil || closeErr != nil {
		return false, invalid
	}
	if err = isolation.ReadOnly(f.Name()); err != nil {
		return false, err
	}
	if err = os.Rename(f.Name(), filepath.Join(g.dir, "openclaw.json")); err != nil {
		return false, err
	}
	g.content = content
	return true, nil
}
func (r *Resident) watch(c platform.Config, env []string, source string) error {
	dir, err := os.MkdirTemp(c.Root, "gateway-")
	if err != nil {
		return err
	}
	r.gateway = &gatewayProfile{dir: dir, environment: profileEnvironment(env)}
	if err = isolation.Traversable(dir); err != nil {
		return err
	}
	if _, err = r.gateway.publish(source); err != nil {
		return err
	}
	for i, pair := range env {
		if strings.HasPrefix(pair, "OPENCLAW_CONFIG_PATH=") {
			env[i] = "OPENCLAW_CONFIG_PATH=" + filepath.Join(dir, "openclaw.json")
			return nil
		}
	}
	return invalid
}

// Called only after draining the previous generation. On a negative or
// ambiguous acknowledgement, restart before advertising the new grant.
func (r *Resident) ReloadGateway(ctx context.Context, c platform.Config, old, next platform.Snapshot) error {
	if c.Engine != "openclaw" || !openclaw.Direct() {
		r.Close()
		return nil
	}
	work, err := c.Workspace(next)
	if err != nil {
		r.Close()
		return err
	}
	key := workerKey{c.Identity(), r.key.thread, work, next.Revision, c.Generation}
	if c.Mounted && c.Revision != "" && r.gateway != nil && r.process != nil {
		live, proxy, err := next.StartProxyFor(r.ctx, ctx)
		if err == nil && proxy != nil {
			cmd, e := engineCommand(c, live, work)
			if e == nil && r.key.identity == key.identity && r.key.work == work && profileEnvironment(cmd.Env) == r.gateway.environment && proxy.Park() {
				err = r.process.Reload(ctx, func() (bool, error) { return r.gateway.publish(live.Environment["OPENCLAW_CONFIG_PATH"]) }, c.AgentDir(), next.SkillsChanged(old))
				if err == nil {
					r.proxy.Close()
					r.proxy = proxy
					r.key = key
					return nil
				}
			}
			proxy.Close()
		}
	}
	r.Close()
	if ctx.Err() != nil {
		return ctx.Err()
	}
	client, err := r.launch(ctx, Turn{Config: c, Snapshot: next}, work)
	if err != nil {
		r.Close()
		return err
	}
	client.Close()
	if !r.proxy.Park() {
		r.Close()
		return invalid
	}
	r.key = key
	return nil
}

// ReadyGateway verifies the authenticated gateway before registration. Only
// the Runner, with all turns drained, may call this lifecycle operation.
func (r *Resident) ReadyGateway(ctx context.Context, c platform.Config, s platform.Snapshot) error {
	if c.Engine != "openclaw" || !openclaw.Direct() {
		return nil
	}
	if r.process != nil {
		work, err := c.Workspace(s)
		if err != nil {
			return err
		}
		if r.key == (workerKey{c.Identity(), "", work, s.Revision, c.Generation}) {
			client, err := r.process.Connect(ctx)
			if err == nil {
				client.Close()
				return r.proxy.RefreshMountedMCP(s)
			}
			if ctx.Err() != nil {
				return ctx.Err()
			}
		}
		r.Close()
	}
	return r.ReloadGateway(ctx, c, platform.Snapshot{}, s)
}
