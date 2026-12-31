package platform

import (
	"os"
	"strings"

	"aidev/adapter/internal/isolation"
)

type Config struct {
	mountBase     string
	MaxPending    int               `json:"max_pending_runs,omitempty"`
	Command       []string          `json:"command"`
	EngineEnv     map[string]string `json:"engine_env"`
	Timeout       float64           `json:"prompt_timeout,omitempty"`
	Ephemeral     bool              `json:"ephemeral_state"`
	Generation    int64             `json:"generation"`
	Revision      string            `json:"source_revision"`
	Poll          float64           `json:"poll_seconds,omitempty"`
	IncludePrompt *bool             `json:"include_prompt"`
	Names         []string          `json:"mcp_names"`
	SkillIDs      []int64           `json:"skill_ids"`
	Pins          map[int64]string  `json:"skill_versions"`
	AuthOrigins   []string          `json:"mcp_auth_origins"`
	Downloads     []string          `json:"download_origins"`
	Native        map[string]any    `json:"native_config"`
	Mounted       bool              `json:"mounted_storage"`
	Provider      string            `json:"openclaw_model_provider"`
	PlatformModel bool              `json:"platform_model"`
	HermesGateway []string          `json:"hermes_gateway_command"`
	HermesModel   bool              `json:"hermes_platform_model"`
	Source        string            `json:"config_source,omitempty"`
	Endpoint      string            `json:"endpoint"`
	Agent         string            `json:"agent_code"`
	App           string            `json:"agent_app_code"`
	Tenant        string            `json:"tenant_id"`
	Subject       string            `json:"subject_id"`
	Engine        string            `json:"engine"`
	Root          string            `json:"root"`
	Version       string            `json:"version"`
}

func (c Config) Runnable() bool { return c.Supported() && (c.Mounted || !isolation.Active()) }

func (c Config) Supported() bool {
	if c.Mounted && (c.Source != "agent_info" || isolation.Check() != nil) {
		return false
	}
	switch c.Engine {
	case "hermes":
		return c.HermesGateway == nil || len(c.HermesGateway) > 0 && strings.TrimSpace(c.HermesGateway[0]) != ""
	case "openclaw", "opencode", "pi":
		return true
	}
	return false
}

func (c Config) ManagedHermes() []string {
	if c.Engine != "hermes" {
		return nil
	}
	if os.Getenv("AIDEV_HERMES_MANAGED_GATEWAY") == "1" {
		return []string{"hermes", "gateway", "run", "--quiet", "--no-supervise", "--external-supervisor"}
	}
	return c.HermesGateway
}

// Python's json.dumps defaults to ASCII escapes and a space after each
// comma. The resulting bytes are part of the existing SQLite identity.
func (c Config) Identity() string {
	parts := []string{strings.TrimRight(c.Endpoint, "/"), c.Tenant, c.Agent, c.App, c.Engine}
	if c.Subject != "" {
		parts = append(parts, c.Subject)
	}
	digest, _ := fingerprint(parts)
	return digest
}
