package platform

import (
	"encoding/json"
	"strings"
)

// Identity is kept in memory, outside the rendered snapshot and engine env.
type AgentIdentity struct{ ID, Name, Type, Catalogue, UpdatedBy string }

func subject(fields object) AgentIdentity {
	read := func(def string, keys ...string) string {
		for _, key := range keys {
			if v, ok := fields[key].(string); ok && len(v) <= 512 && strings.TrimSpace(v) != "" {
				return strings.TrimSpace(v)
			}
		}
		return def
	}
	key := "id"
	if fields[key] == nil {
		key = "agent_id"
	}
	id := read("", key)
	if n, ok := fields[key].(json.Number); ok {
		if i, e := n.Int64(); e == nil && i > 0 {
			id = n.String()
		}
	}
	return AgentIdentity{id, read("", "name", "agent_name"), read("third_party", "agent_type", "type"), read("unknown", "service_catalogue"), read("unknown", "updated_by")}
}
func (s Snapshot) AgentIdentity() AgentIdentity { return s.subject }
