package protocol

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
)

func TestPublishedReload(t *testing.T) {
	const revision = "4907b54c85f6b3f2f829a156f84c96e6b21b2c93974e2c59da9ea3d55ec57aa2"
	data := []byte(`{"revision":"` + revision + `","agent_version":"v1","generation":7,"access_token":"sensitive","proof":"sensitive","allow_config_reuse":true}`)
	r, err := ParseReload(data, "v0", 6)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(fmt.Sprintf("%v %+v %#v", r, r, r), "sensitive") {
		t.Fatal("sensitive reload log")
	}
	b, err := json.Marshal(r)
	if err != nil || strings.Contains(string(b), "allow_config_reuse") || r.MCP == nil {
		t.Fatal("invalid normalized frame")
	}
	if _, err = ParseReload(data, "draft", 6); err != ErrInvalidReload {
		t.Fatal(err)
	}
	if _, err = ParseReload(data, "v0", 7); err != ErrStaleReload {
		t.Fatal(err)
	}
	if _, err = ParseReload([]byte(strings.Replace(string(data), "v1", "v2", 1)), "v0", 6); err != ErrInvalidReload {
		t.Fatal(err)
	}
}

func TestDraftReload(t *testing.T) {
	frame := object{"revision": strings.Repeat("a", 64), "generation": 2, "access_token": "a", "proof": "p"}
	b, err := json.Marshal(frame)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = ParseReload(b, "draft", 1); err != nil {
		t.Fatal(err)
	}
	if _, err = ParseReload(b, "v1", 1); err != ErrInvalidReload {
		t.Fatal(err)
	}
	for k, v := range (object{"revision": "bad", "generation": "2", "credential_version": 0, "access_token": "", "proof": "", "agent_version": "v1", "mcp": nil}) {
		old, ok := frame[k]
		frame[k] = v
		b, err = json.Marshal(frame)
		if err != nil {
			t.Fatal(err)
		}
		if _, err = ParseReload(b, "draft", 1); err != ErrInvalidReload {
			t.Errorf("accepted invalid %s", k)
		}
		if ok {
			frame[k] = old
		} else {
			delete(frame, k)
		}
	}
}

func TestReloadDiagnosticFormatting(t *testing.T) {
	r := Reload{Generation: 8, Proof: "internal-only", AccessToken: "for-test"}
	if fmt.Sprintf("%v %#v", r, &r) != "Reload(generation=8) Reload(generation=8)" {
		t.Fatal("reload diagnostics contain grant material")
	}
}
