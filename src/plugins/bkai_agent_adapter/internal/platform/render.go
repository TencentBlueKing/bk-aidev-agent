package platform

import (
	"bytes"
	"context"
	"encoding/json"

	"path/filepath"
	"regexp"
	"strings"
)

type object = map[string]any
type server struct {
	Code       string `json:"mcp_code"`
	Status     string `json:"status"`
	URL        string `json:"url"`
	Transport  string `json:"transport"`
	Credential string `json:"credential_type"`
	All        *bool  `json:"is_selected_all"`
	Tools      []struct {
		Name string `json:"tool_name"`
	} `json:"selected_tools"`
}

func (c Config) servers(ctx context.Context, items []server) (object, error) {
	ready := map[string]server{}
	seen := map[string]bool{}
	names := c.Names
	for _, s := range items {
		if s.Code == "" || seen[s.Code] {
			return nil, invalid
		}
		seen[s.Code] = true
		if s.Status != "ready" || s.URL == "" {
			continue
		}
		ready[s.Code] = s
		if c.Names == nil {
			names = append(names, s.Code)
		}
	}
	out := object{}
	for _, name := range names {
		s, ok := ready[name]

		if !ok || !namePattern.MatchString(name) || (s.Credential == "blueapps" && !c.Supported()) || name == "aidev_runtime" {
			return nil, invalid
		}
		u, err := remote(s.URL)
		if err != nil {
			return nil, err
		}
		// remoteTransport validates and pins DNS results at dial time.
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		transport := strings.ReplaceAll(s.Transport, "_", "-")
		switch transport {
		case "", "http":
			transport = "streamable-http"
		case "sse", "streamable-http":
		default:
			return nil, invalid
		}
		entry := object{"url": s.URL, "transport": transport}
		if c.Supported() {
			if s.Credential == "blueapps" && !c.authorizedOrigin(u) {
				return nil, invalid
			}
			entry["url"] = placeholder
			if c.Engine == "hermes" && transport != "sse" {
				delete(entry, "transport")
			}
			if c.Engine == "opencode" {
				entry = object{"url": placeholder, "type": "remote"}
			}
		}
		if s.All != nil && !*s.All {
			var tools []string
			for _, tool := range s.Tools {
				if strings.ContainsAny(tool.Name, "*?[") {
					return nil, invalid
				}
				if tool.Name != "" {
					tools = append(tools, tool.Name)
				}
			}
			if len(tools) == 0 {
				if c.Engine == "opencode" {
					entry["disabled"] = true
				} else {
					entry["enabled"] = false
				}
			} else {
				switch c.Engine {
				case "hermes":
					entry["tools"] = object{"include": tools}
				case "openclaw":
					entry["toolFilter"] = object{"include": tools}
				case "pi":
					entry["selectedTools"] = tools
				case "opencode": // Applied at the loopback boundary.
				default:
					return nil, invalid
				}
			}
		}
		out[name] = entry
	}
	return out, nil
}

var modelCode = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")

func supportsVision(data info) bool {
	for _, src := range []object{data.Model, data.PromptSetting} {
		upload, _ := src["support_upload"].(object)
		if vision, ok := upload["vision"].(bool); ok {
			return vision
		}
	}
	return false
}

func (c Config) model(data info) (string, bool, error) {
	if c.Provider == "" && !c.PlatformModel && !c.HermesModel {
		return "", false, nil
	}
	if (c.Engine == "openclaw") != (c.Provider != "") || c.Provider != "" && c.PlatformModel {
		return "", false, invalid
	}
	name, _ := data.Model["llm_code"].(string)
	if !modelCode.MatchString(name) {
		return "", false, invalid
	}
	return name, supportsVision(data), nil
}

func section(parent object, key string) object {
	child, _ := parent[key].(object)
	if child == nil {
		child = object{}
		parent[key] = child
	}
	return child
}
func setDefault(o object, k string, v any) {
	if _, ok := o[k]; !ok {
		o[k] = v
	}
}
func addPath(o object, k, value string) error {
	paths, ok := o[k].([]any)
	if !ok && o[k] != nil {
		return invalid
	}
	for _, p := range paths {
		if p == value {
			return nil
		}
	}
	o[k] = append(paths, value)
	return nil
}

func (c Config) render(stage, final, text string, servers object, model string, vision bool) (map[string]string, error) {
	cfg := object{}
	if c.Native != nil {
		raw, err := json.Marshal(c.Native)
		if err != nil {
			return nil, err
		}
		decoder := json.NewDecoder(bytes.NewReader(raw))
		decoder.UseNumber()
		if err = decoder.Decode(&cfg); err != nil {
			return nil, err
		}
	}
	input := []string{"text"}
	if vision {
		input = append(input, "image")
	}
	models := []object{{"id": model, "name": model, "input": input}}
	switch c.Engine {
	case "hermes":
		return renderHermes(stage, final, cfg, servers, model, vision)
	case "pi":
		settings := section(cfg, "settings")
		setDefault(settings, "enableInstallTelemetry", false)
		doc := section(cfg, "models")
		if model != "" {
			provider := object{"baseUrl": "http://127.0.0.1:0/v1", "api": "openai-completions", "models": models}
			section(doc, "providers")["bkaidev"] = provider
			settings["defaultProvider"] = "bkaidev"
			settings["defaultModel"] = model
		}
		for file, value := range map[string]object{"settings.json": settings, "models.json": doc, "mcp.json": {"mcpServers": servers}} {
			if err := writeJSON(filepath.Join(stage, file), value); err != nil {
				return nil, err
			}
		}
		return map[string]string{"PI_CODING_AGENT_DIR": final}, nil
	case "openclaw":
		configureOpenClaw(cfg, c.Timeout)
		defaults := section(section(cfg, "agents"), "defaults")
		defaults["workspace"] = filepath.Join(final, "workspace")
		defaults["skipBootstrap"] = true
		if c.Mounted {
			if err := c.mountProfile(cfg, stage, servers); err != nil {
				return nil, err
			}
		}
		section(cfg, "mcp")["servers"] = servers
		if model != "" {
			provider := section(section(section(cfg, "models"), "providers"), c.Provider)
			if base, _ := provider["baseUrl"].(string); base == "" {
				return nil, invalid
			}
			provider["baseUrl"] = "http://127.0.0.1:0/v1"
			delete(provider, "apiKey")
			headers := section(provider, "headers")
			for key := range headers {
				switch strings.ToLower(key) {
				case "authorization", "x-bkapi-authorization", "x-bk-tenant-id", "x-api-key":
					delete(headers, key)
				}
			}
			headers["X-Model-Name"] = model
			section(section(section(cfg, "skills"), "workshop"), "autonomous")["mode"] = "off"
			provider["models"] = models
			defaults["model"] = c.Provider + "/" + model
		}
		return map[string]string{"OPENCLAW_CONFIG_PATH": filepath.Join(final, "openclaw.json")}, writeJSON(filepath.Join(stage, "openclaw.json"), cfg)
	case "opencode":
		setDefault(cfg, "$schema", "https://opencode.ai/config.json")
		setDefault(cfg, "permission", "allow")
		setDefault(cfg, "autoupdate", false)
		title := false
		for _, key := range []string{"agent", "mode", "agents"} {
			v, _ := cfg[key].(object)
			if _, ok := v["title"]; ok {
				title = true
			}
		}
		if !title {
			section(cfg, "agents")["title"] = object{"disabled": true}
		}
		if len(servers) > 0 {
			section(cfg, "mcp")["servers"] = servers
		} else {
			delete(cfg, "mcp")
		}
		if model != "" {
			// The upstream address and credentials stay in the adapter. Only the
			// per-turn runtime copy gets a live loopback address.
			provider := object{"name": "AIDev Platform", "package": "@ai-sdk/openai-compatible", "settings": object{"baseURL": "http://127.0.0.1:0/v1"}}
			section(cfg, "providers")["bkaidev"] = provider
			cfg["model"] = "bkaidev/" + model
			provider["models"] = object{model: object{"name": model, "capabilities": object{"input": input}}}
		}
		if strings.TrimSpace(text) != "" {
			if err := addPath(cfg, "instructions", filepath.Join(final, "AGENTS.md")); err != nil {
				return nil, err
			}
		}
		if paths, ok := cfg["skills"].([]any); ok {
			cfg["skills"] = object{"paths": paths}
		}
		if err := addPath(section(cfg, "skills"), "paths", filepath.Join(final, "skills")); err != nil {
			return nil, err
		}
		return map[string]string{"OPENCODE_CONFIG": filepath.Join(final, "opencode.json"), "OPENCODE_CONFIG_DIR": final}, writeJSON(filepath.Join(stage, "opencode.json"), cfg)
	}
	return nil, invalid
}
