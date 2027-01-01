package platform

import (
	"encoding/json"
	"os"
	"path/filepath"
	"syscall"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/telemetry"
)

// Only an ephemeral engine profile may contain the local receiver bearer.
func (s *Snapshot) BindReceiver(r *telemetry.Receiver) { s.receiver = r }
func configureDiagnostics(cfg object, receiver *telemetry.Receiver) string {
	if receiver == nil {
		return ""
	}
	endpoint, auth := receiver.Settings()
	plugins := section(cfg, "plugins")
	setDefault(plugins, "allow", []any{"openai"})
	allowed, ok := plugins["allow"].([]any)
	if !ok {
		return ""
	}
	found := false
	for _, v := range allowed {
		if v == "diagnostics-otel" {
			found = true
		}
	}
	if !found {
		plugins["allow"] = append(allowed, "diagnostics-otel")
	}
	section(plugins, "entries")["diagnostics-otel"] = object{"enabled": true}
	cfg["diagnostics"] = object{"enabled": true, "otel": object{"enabled": true, "traces": true, "metrics": receiver.MetricsEnabled(), "protocol": "http/protobuf", "headers": object{"Authorization": auth}, "logs": false, "captureContent": false, "serviceName": "openclaw-gateway"}}
	return endpoint
}

func configureOpenClaw(cfg object, timeout float64) {
	cfg["gateway"] = object{"mode": "local", "bind": "loopback", "port": 18789, "reload": object{"mode": "off"}, "controlUi": object{"enabled": false}}
	delete(cfg, "channels")
	defaults := section(section(cfg, "agents"), "defaults")
	setDefault(defaults, "maxConcurrent", 10)
	if timeout < 1 {
		timeout = 1
	}
	setDefault(defaults, "timeoutSeconds", int(timeout))
	if logging, ok := cfg["logging"].(object); ok {
		delete(logging, "redactSensitive")
	} else {
		delete(cfg, "logging")
	}
	setDefault(section(section(cfg, "models"), "catalogRefresh"), "enabled", false)
	setDefault(section(cfg, "update"), "checkOnStart", false)
}
func (p *ModelProxy) prepareOpenClaw(s *Snapshot) error {
	cfg, err := readProfile(s.Path, "openclaw.json")
	if err != nil {
		return err
	}
	if p.route.model != "" {
		provider := section(section(section(cfg, "models"), "providers"), p.route.config.Provider)
		provider["baseUrl"] = "http://" + p.host + "/v1"
		provider["apiKey"] = p.key
	}
	if err = p.installMCP(cfg); err != nil {
		return err
	}
	endpoint := configureDiagnostics(cfg, s.receiver)
	if openclaw.Direct() && len(p.routes) > 0 {
		var names []string
		for name := range p.route.mcp {
			names = append(names, name)
		}
		if p.builtin != nil {
			names = append(names, builtinName)
		}
		p.scope, err = InstallGatewayScope(cfg, p.dir, names)
		if err != nil {
			return err
		}
	}
	path := filepath.Join(p.dir, "openclaw.json")
	if err = writeJSON(path, cfg); err != nil {
		return err
	}
	token, err := nonce()
	if err != nil {
		return err
	}
	env := map[string]string{"OPENCLAW_CONFIG_PATH": path, "OPENCLAW_GATEWAY_TOKEN": token, "OPENCLAW_SKIP_CHANNELS": "1"}
	if endpoint != "" {
		env["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
	}
	for key, name := range map[string]string{"OPENCLAW_STATE_DIR": "openclaw-state", "TMPDIR": "openclaw-tmp", "XDG_CACHE_HOME": "openclaw-cache"} {
		dir := filepath.Join(p.route.config.Root, name)
		if key == "OPENCLAW_STATE_DIR" && p.route.config.Mounted {
			dir, err = p.route.config.stateDir()
			if err != nil {
				return err
			}
		}
		if e := os.Mkdir(dir, 0700); e != nil && !os.IsExist(e) {
			return e
		}
		st, e := os.Lstat(dir)
		if e != nil || !st.IsDir() {
			return invalid
		}
		if err = isolation.Writable(dir); err != nil {
			return err
		}
		env[key] = dir
	}
	if err = isolation.Traversable(p.dir); err != nil {
		return err
	}
	if err = isolation.ReadOnly(path); err != nil {
		return err
	}
	if p.route.config.Mounted {
		if err = p.publishMCP(s, cfg); err != nil {
			return err
		}
	}
	s.Environment = env
	return nil
}

// The image-facing copy may carry an ephemeral listener address. The
// separate immutable snapshot never does.
func (p *ModelProxy) publishMCP(s *Snapshot, cfg object) error {
	c := p.route.config
	root, linked, err := c.publicationRoot()
	if err != nil {
		return err
	}
	lock, err := lockRoot(root, c.Identity())
	if err != nil {
		return err
	}
	defer lock.Close()
	if linked {
		current, e := os.Readlink(filepath.Join(root, "current"))
		if e != nil || !mountedRevision.MatchString(current) || current != s.Revision {
			return invalid
		}
		root = filepath.Join(root, current)
		dir, e := volumeDir(root)
		if e != nil {
			return e
		}
		st, e := dir.Stat()
		dir.Close()
		if e != nil || int(st.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() || st.Mode().Perm()&0022 != 0 {
			return invalid
		}
	}
	manifest, err := readProfile(root, "manifest.json")
	if err != nil || manifest["revision"] != s.Revision {
		return invalid
	}
	servers := object{}
	for name, v := range section(section(cfg, "mcp"), "servers") {
		srv, _ := v.(object)
		if srv == nil {
			return invalid
		}
		copy := object{}
		for k, val := range srv {
			if k != "headers" {
				copy[k] = val
			}
		}
		servers[name] = copy
	}
	tmp, err := os.CreateTemp(root, ".mcp-")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	err = json.NewEncoder(tmp).Encode(object{"mcpServers": servers})
	closeErr := tmp.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	if err = isolation.ReadOnly(tmp.Name()); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), filepath.Join(root, "mcp.json"))
}

// Restore the live listener after a rollback republished the old snapshot.
func (p *ModelProxy) RefreshMountedMCP(s Snapshot) error {
	if !p.route.config.Mounted {
		return nil
	}
	cfg, e := readProfile(p.dir, "openclaw.json")
	if e != nil {
		return e
	}
	return p.publishMCP(&s, cfg)
}
