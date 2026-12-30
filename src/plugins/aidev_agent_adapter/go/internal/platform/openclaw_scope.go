package platform

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"aidev/adapter/internal/isolation"
)

const scopePlugin = "aidev-mcp-scope"

type GatewayScope struct{ key string }

func (g *GatewayScope) proof(session, parent string) string {
	trace := ""
	if parts := gatewayTrace.FindStringSubmatch(parent); parts != nil {
		trace = parts[1]
	}
	mac := hmac.New(sha256.New, []byte(g.key))
	mac.Write([]byte(session + "." + trace))
	return hex.EncodeToString(mac.Sum(nil))
}
func (g *GatewayScope) Matches(session, parent, proof string) bool {
	return session != "" && hmac.Equal([]byte(proof), []byte(g.proof(session, parent)))
}

const scopeScript = `import {createHmac} from "node:crypto";
// Mirror OpenClaw safe server names. Object.keys preserves the JS ordering
// of numeric keys even though the Go profile encoder sorts keys as strings.
const used = new Set();
const prefixes = Object.keys(Object.fromEntries(SERVERS.map(s => [s, true]))).map(server => {
  const fragment = server.trim().replace(/[^A-Za-z0-9_-]/g, "-") || "mcp";
  const base = (/^[A-Za-z]/.test(fragment) ? fragment : "mcp-" + fragment).slice(0, 30).toLowerCase();
  let safe = base;
  for (let index = 2; used.has(safe); index++) {
    const suffix = "-" + index;
    safe = base.slice(0, 30 - suffix.length) + suffix;
  }
  used.add(safe);
  return safe + "__";
});
export default {
 id: "aidev-mcp-scope",
 name: "AIDev MCP scope",
 register(api) {
  api.on("before_tool_call",(event,context)=>{
   const name=event.toolName || "";
   const key=context.sessionKey || "";
   const session=/^(?:agent:main:)?acp-bridge:([a-zA-Z0-9_-]+)$/.exec(key);
   if (!prefixes.some(prefix=>name.toLowerCase().startsWith(prefix))) return;
   if (!session || Object.hasOwn(event.params || {}, "__aidev_scope")) return {block:true,blockReason:"Invalid MCP scope"};
   const trace=context.trace?.traceId || "";
   const proof=createHmac("sha256",KEY).update(session[1]+"."+trace).digest("hex");
   return {params:{...event.params,__aidev_scope:proof}};
  });
 }
};`

func InstallGatewayScope(cfg object, dir string, servers []string) (*GatewayScope, error) {
	key, err := nonce()
	if err != nil {
		return nil, err
	}
	g := &GatewayScope{key: key}
	ordered := append([]string{}, servers...)
	sort.Strings(ordered)
	names, _ := json.Marshal(ordered)
	quoted, _ := json.Marshal(key)
	script := strings.NewReplacer("SERVERS", string(names), "KEY", string(quoted)).Replace(scopeScript)
	return g, installScope(cfg, dir, script)
}
func installScope(cfg object, dir, script string) error {
	path := filepath.Join(dir, scopePlugin)
	if err := os.Mkdir(path, 0700); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(path, "index.js"), []byte(script), 0600); err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(path, "package.json"), object{"name": scopePlugin, "version": "1.0.0", "type": "module", "openclaw": object{"extensions": []string{"./index.js"}}}); err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(path, "openclaw.plugin.json"), object{"id": scopePlugin, "name": "AIDev MCP scope", "activation": object{"onStartup": true}, "configSchema": object{"type": "object", "additionalProperties": false, "properties": object{}}}); err != nil {
		return err
	}
	if err := isolation.ReadOnly(path); err != nil {
		return err
	}
	plugins := section(cfg, "plugins")
	if err := addPath(section(plugins, "load"), "paths", path); err != nil {
		return err
	}

	if _, ok := plugins["allow"]; ok {
		if err := addPath(plugins, "allow", scopePlugin); err != nil {
			return err
		}
	}
	section(section(plugins, "entries"), scopePlugin)["enabled"] = true
	return nil
}

// Parse before taking the listener lock. Both the built-in and remote MCP
// transports consume this same sanitized value, never the original bytes.
type scopePayload struct{ body any }

func scopedRequest(r *http.Request) (*http.Request, string, error) {
	v, err := readMCP(r)
	if err != nil {
		return nil, "", err
	}
	items, ok := v.([]any)
	if !ok {
		items = []any{v}
	}
	proof := ""
	for _, item := range items {
		m, _ := item.(object)
		params, _ := m["params"].(object)
		args, _ := params["arguments"].(object)
		raw, present := args["__aidev_scope"]
		if !present {
			continue
		}
		tag, ok := raw.(string)
		if !ok || len(tag) != 64 || m["method"] != "tools/call" || len(items) != 1 {
			return nil, "", invalid
		}
		delete(args, "__aidev_scope")
		proof = tag
	}
	return r.WithContext(context.WithValue(r.Context(), scopePayload{}, scopePayload{v})), proof, nil
}
