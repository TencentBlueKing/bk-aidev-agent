package platform

import (
	"aidev/adapter/internal/isolation"
	"embed"
	"os"
	"path/filepath"
)

// The Go module embeds the existing Pi extensions so a standalone binary
// does not depend on the Python installation. Tests check source parity.
//go:embed pi/aidev-context.js pi/aidev-mcp.js
var piHooks embed.FS

func readProfile(dir, name string) (object, error) {
	b, err := os.ReadFile(filepath.Join(dir, name))
	if err != nil {
		return nil, err
	}
	raw, err := parsePayload(b)
	cfg, ok := raw.(object)
	if err != nil || !ok {
		return nil, invalid
	}
	return cfg, nil
}

func (p *ModelProxy) preparePi(s *Snapshot) error {
	home := p.dir
	for _, name := range []string{"aidev-context.js", "aidev-mcp.js"} {
		raw, err := piHooks.ReadFile("pi/" + name)
		if err != nil {
			return err
		}
		if err = os.WriteFile(filepath.Join(home, name), raw, 0600); err != nil {
			return err
		}
	}
	mcp, err := readProfile(s.Path, "mcp.json")
	if err != nil {
		return err
	}
	servers := section(mcp, "mcpServers")
	cfg := object{"mcp": object{"servers": servers}}
	if err = p.installMCP(cfg); err != nil {
		return err
	}
	env := map[string]string{"PI_CODING_AGENT_DIR": home, "AIDEV_PI_MCP_CONFIG": filepath.Join(home, "mcp.json")}
	key, err := nonce()
	if err != nil {
		return err
	}
	p.registry.path = "/" + key[:32]
	env["AIDEV_PI_TOOL_REGISTRY_URL"] = "http://" + p.host + p.registry.path
	p.BeginPiRegistration()
	if p.builtin != nil {
		env["AIDEV_PI_BUILTIN_MCP"] = servers[builtinName].(object)["url"].(string)
		delete(servers, builtinName)
	}
	settings, err := readProfile(s.Path, "settings.json")
	if err != nil {
		return err
	}
	models, err := readProfile(s.Path, "models.json")
	if err != nil {
		return err
	}
	if p.route.model != "" {
		provider := section(section(models, "providers"), "bkaidev")
		provider["baseUrl"] = "http://" + p.host + "/v1"
		provider["apiKey"] = p.key
	}
	for file, v := range map[string]object{"mcp.json": mcp, "models.json": models, "settings.json": settings} {
		if err = writeJSON(filepath.Join(home, file), v); err != nil {
			return err
		}
	}
	if c := p.route.config; c.Mounted {
		if err = isolation.ReadOnly(home); err != nil {
			return err
		}
		for k, path := range map[string]string{"TMPDIR": filepath.Join(c.Root, "pi-tmp"), "XDG_CACHE_HOME": filepath.Join(c.Root, "pi-cache")} {
			if err = engineDir(path); err != nil {
				return err
			}
			env[k] = path
		}
		s.Environment = env
		return nil
	}
	for _, name := range []string{"TMPDIR", "XDG_CACHE_HOME"} {
		dir := filepath.Join(home, name)
		if err = os.Mkdir(dir, 0700); err != nil {
			return err
		}
		env[name] = dir
	}
	s.Environment = env
	return nil
}
func (s Snapshot) PiModel() string {
	if s.route == nil {
		return ""
	}
	return s.route.model
}
