package protocol

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"
)

var revisionFormat = regexp.MustCompile("^[0-9a-f]{64}$")
var ErrInvalidReload = errors.New("invalid configuration reload")
var ErrStaleReload = errors.New("stale configuration generation")

type Reload struct {
	TraceParent       any                        `json:"traceparent,omitempty"`
	TraceState        any                        `json:"tracestate,omitempty"`
	CredentialVersion *int64                     `json:"credential_version,omitempty"`
	Revision          string                     `json:"revision"`
	Generation        int64                      `json:"generation"`
	AgentVersion      *string                    `json:"agent_version,omitempty"`
	MCP               map[string]json.RawMessage `json:"mcp"`
	AccessToken       string                     `json:"access_token"`
	Proof             string                     `json:"proof"`
}

func (r Reload) String() string   { return fmt.Sprintf("Reload(generation=%d)", r.Generation) }
func (r Reload) GoString() string { return r.String() }

func PublishedRevision(version string, generation int64) string {
	return fmt.Sprintf("%x", sha256.Sum256([]byte(fmt.Sprintf("agent-info:%s:%d", version, generation))))
}

// ParseReload accepts both config.reload payloads and nested adapter.upgrade
// reloads. Epoch, trace context and reuse decisions belong to the caller.
func ParseReload(data []byte, currentVersion string, currentGeneration int64) (*Reload, error) {
	r := Reload{MCP: map[string]json.RawMessage{}}
	if !utf8.Valid(data) || json.Unmarshal(data, &r) != nil || r.MCP == nil || r.Generation < 1 || r.AccessToken == "" || r.Proof == "" || !revisionFormat.MatchString(r.Revision) || (r.CredentialVersion != nil && *r.CredentialVersion < 1) {
		return nil, ErrInvalidReload
	}
	if currentVersion == "draft" {
		if r.AgentVersion != nil && *r.AgentVersion != "draft" {
			return nil, ErrInvalidReload
		}
	} else {
		if r.AgentVersion == nil {
			return nil, ErrInvalidReload
		}
		v := *r.AgentVersion
		if v == "" || v == "draft" || utf8.RuneCountInString(v) > 64 || strings.ContainsAny(v, "/\\") || strings.IndexFunc(v, unicode.IsSpace) >= 0 || r.Revision != PublishedRevision(v, r.Generation) {
			return nil, ErrInvalidReload
		}
	}
	if r.Generation <= currentGeneration {
		return nil, ErrStaleReload
	}
	return &r, nil
}
