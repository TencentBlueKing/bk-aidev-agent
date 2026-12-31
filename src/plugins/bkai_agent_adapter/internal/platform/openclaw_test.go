package platform

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func OpenClawFixture(t *testing.T) (Config, Snapshot) {
	t.Helper()
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["model"] = object{"llm_code": "primary", "support_upload": object{"vision": true}, "fallback_vision_model": "vision"}
		data["runtime_mcp"] = true
		data["resources"] = []object{}
		respond(w, data)
	})
	cl.c.Engine = "openclaw"
	cl.c.Version = "v1"
	cl.c.Timeout = 10
	cl.c.Provider = "gateway"
	cl.c.Native = object{"channels": object{"test": true}, "gateway": object{"bind": "lan", "auth": object{"token": "obsolete"}}, "models": object{"providers": object{"gateway": object{"baseUrl": "https://gateway.example/v1", "apiKey": "obsolete", "headers": object{"Authorization": "obsolete", "X-Bkapi-Authorization": "obsolete", "x-bk-tenant-id": "obsolete"}}}}}
	cl.c.EngineEnv = map[string]string{"OPENCLAW_APP_AUTH": "obsolete", "OPENCLAW_MODEL_KEY": "obsolete", "OPENCLAW_GATEWAY_TOKEN": "obsolete"}
	s, e := cl.Sync(context.Background())
	must(t, e)
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Model-Name") != "vision" {
			t.Error("wrong fallback model")
		}
		w.Write([]byte(`{"choices":[{"message":{"content":"recognized-image"}}]}`))
	}))
	t.Cleanup(up.Close)
	s.route.transport = up.Client().Transport
	s.route.endpoint = up.URL
	return cl.c, s
}
func TestOpenClawPrivateProfile(t *testing.T) {
	_, s := OpenClawFixture(t)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	b, e := os.ReadFile(s.Environment["OPENCLAW_CONFIG_PATH"])
	must(t, e)
	for _, secret := range []string{"test-token", "test-secret", "obsolete", "gateway.example", p.key, live.Environment["OPENCLAW_GATEWAY_TOKEN"]} {
		if strings.Contains(string(b), secret) {
			t.Fatal("credential persisted")
		}
	}
	cfg, e := readProfile(p.dir, "openclaw.json")
	must(t, e)
	gateway := cfg["gateway"].(object)
	if cfg["channels"] != nil || gateway["bind"] != "loopback" || gateway["reload"].(object)["mode"] != "off" {
		t.Fatal("unsafe gateway configuration")
	}
	provider := cfg["models"].(object)["providers"].(object)["gateway"].(object)
	if provider["apiKey"] != p.key || provider["baseUrl"] != "http://"+p.host+"/v1" || len(provider["headers"].(object)) != 1 {
		t.Fatal("model route mismatch")
	}
	endpoint := cfg["mcp"].(object)["servers"].(object)[builtinName].(object)["url"].(string)
	if !strings.HasPrefix(endpoint, "http://"+p.host+"/mcp/") {
		t.Fatal("missing MCP route")
	}
	if live.Environment["OPENCLAW_CONFIG_PATH"] == s.Environment["OPENCLAW_CONFIG_PATH"] {
		t.Fatal("shared profile")
	}
	p.Close()
	if _, e = os.Stat(filepath.Join(p.dir, "openclaw.json")); !os.IsNotExist(e) {
		t.Fatal("turn profile retained")
	}
}
