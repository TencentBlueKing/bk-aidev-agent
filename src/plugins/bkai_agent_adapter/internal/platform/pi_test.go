package platform

import (
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

func PiFixture(t *testing.T) (Config, Snapshot) {
	t.Helper()
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, knowledgePath) {
			respond(w, object{"knowledge_content": []string{"来源链接：https://docs/a"}, "reference_documents": []object{{"path": "https://docs/a"}}})
			return
		}
		data := withKnowledge()
		data["runtime_mcp"] = true
		data["resources"] = []object{{"type": "knowledgebase", "id": 1}}
		data["model"] = object{"support_upload": object{"vision": true}}
		respond(w, data)
	})
	s, err := cl.Sync(context.Background())
	must(t, err)
	return cl.c, s
}
func TestPiHookParity(t *testing.T) {
	// SHA-256 of the two shipped hooks at SDK 975bcccf.
	for name, want := range map[string]string{"aidev-context.js": "1fc18250ae76509fe16d69e9332c7bef74565e7c2bf61dd157e848be5686cf78", "aidev-mcp.js": "e25bfdab3d79ae038a2fb57f8e83d523eae0ee050a9836afbe1b66b5f0de7e7a"} {
		got, e := piHooks.ReadFile("pi/" + name)
		must(t, e)
		if fmt.Sprintf("%x", sha256.Sum256(got)) != want {
			t.Fatal("Pi hook differs from SDK baseline")
		}
	}
}
func TestPiPrivateProfile(t *testing.T) {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["model"] = object{"llm_code": "entry", "support_upload": object{"vision": true}}
		data["mcps"] = []object{{"mcp_code": "docs", "status": "ready", "url": "https://192.0.2.1/mcp", "credential_type": "blueapps"}}
		data["runtime_mcp"] = true
		respond(w, data)
	})
	cl.c.AuthOrigins = []string{"https://192.0.2.1"}
	cl.c.Native = object{"model": object{"base_url": "https://gateway.example/v1"}}
	cl.c.PlatformModel = true
	s, e := cl.Sync(context.Background())
	must(t, e)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	mcp, e := readProfile(p.dir, "mcp.json")
	must(t, e)
	servers := mcp["mcpServers"].(object)
	pat := regexp.MustCompile(`^http://127\.0\.0\.1:[0-9]+/[a-zA-Z0-9_-]{32}$`)
	if len(servers) != 1 || !pat.MatchString(servers["docs"].(object)["url"].(string)) || !pat.MatchString(live.Environment["AIDEV_PI_BUILTIN_MCP"]) {
		t.Fatal("Pi extension endpoints")
	}
	model, e := readProfile(p.dir, "models.json")
	must(t, e)
	provider := model["providers"].(object)["bkaidev"].(object)
	if provider["apiKey"] != p.key || provider["baseUrl"] != "http://"+p.host+"/v1" || live.PiModel() != "entry" {
		t.Fatal("bad model profile")
	}
	for _, name := range []string{"models.json", "settings.json", "mcp.json"} {
		raw, e := os.ReadFile(filepath.Join(s.Path, name))
		must(t, e)
		for _, forbidden := range []string{"test-token", "test-secret", p.key, "192.0.2.1", "gateway.example"} {
			if bytes.Contains(raw, []byte(forbidden)) {
				t.Fatal("leaked profile")
			}
		}
	}
}
