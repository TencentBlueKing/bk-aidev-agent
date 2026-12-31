package platform

import (
	"crypto/sha256"
	"fmt"
	"io"
	"mime"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"unicode/utf8"
)

// Reports describe names allocated by the running extension. They never
// change the permissions enforced by the MCP proxy.
type PiTool struct{ Server, Transport string }
type piRegistry struct {
	path  string
	mu    sync.Mutex
	epoch uint64
	open  bool
	tools map[string]PiTool
}

func (p *ModelProxy) BeginPiRegistration() {
	r := &p.registry
	r.mu.Lock()
	defer r.mu.Unlock()
	r.epoch++
	r.open = true
	r.tools = nil
}
func (p *ModelProxy) EndPiRegistration() {
	r := &p.registry
	r.mu.Lock()
	defer r.mu.Unlock()
	r.open = false
}
func (p *ModelProxy) PiTool(name string) (PiTool, bool) {
	r := &p.registry
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.open {
		return PiTool{}, false
	}
	v, ok := r.tools[name]
	return v, ok
}
func (p *ModelProxy) registerPi(w http.ResponseWriter, req *http.Request) {
	if req.Host != p.host || req.Header.Values("Origin") != nil || req.URL.RawQuery != "" || req.URL.ForceQuery {
		w.WriteHeader(403)
		return
	}
	if req.Method != "POST" {
		w.WriteHeader(405)
		return
	}
	if media, _, err := mime.ParseMediaType(req.Header.Get("Content-Type")); err != nil || media != "application/json" {
		w.WriteHeader(415)
		return
	}
	r := &p.registry
	r.mu.Lock()
	epoch, open := r.epoch, r.open
	r.mu.Unlock()
	if !open {
		w.WriteHeader(409)
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, req.Body, 256<<10))
	if err != nil {
		w.WriteHeader(413)
		return
	}
	val, err := parsePayload(body)
	payload, ok := val.(object)
	if err != nil || !ok {
		w.WriteHeader(400)
		return
	}
	tools, ok := p.resolvePiTools(payload)
	if !ok {
		w.WriteHeader(400)
		return
	}
	r.mu.Lock()
	accepted := epoch == r.epoch && r.open
	if accepted {
		r.tools = tools
		r.open = false
	}
	r.mu.Unlock()
	if !accepted {
		w.WriteHeader(409)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	io.WriteString(w, `{"ok":true}`)
}

var piName = regexp.MustCompile("^[A-Za-z0-9_.:-]{1,128}$")
var piSuffix = regexp.MustCompile("^[0-9]+$")

func allocatedPiName(name, server, tool string) bool {
	if !piName.MatchString(name) {
		return false
	}
	if name == server+"__"+tool {
		return true
	}
	sum := sha256.Sum256([]byte(server + "\x00" + tool))
	alias := fmt.Sprintf("mcp_%x", sum[:4])
	if utf8.RuneCountInString(tool)+len(alias)+2 <= 128 {
		alias += "__" + tool
	}
	if name == alias {
		return true
	}
	i := strings.LastIndexByte(name, '_')
	if i < 1 || !piSuffix.MatchString(name[i+1:]) || strings.Trim(name[i+1:], "0") == "" {
		return false
	}
	if n := 128 - (len(name) - i); len(alias) > n {
		alias = alias[:n]
	}
	return name[:i] == alias
}
func (p *ModelProxy) resolvePiTools(report object) (map[string]PiTool, bool) {
	builtin, bok := report["builtinTools"].([]any)
	external, eok := report["externalTools"].([]any)
	if !bok || !eok || len(builtin) > 2048 || len(external) > 2048 {
		return nil, false
	}
	blocked := map[string]bool{"read": true, "bash": true, "edit": true, "write": true, "grep": true, "find": true, "ls": true}
	for _, raw := range builtin {
		name, _ := raw.(string)
		if name == "" || utf8.RuneCountInString(name) > 128 {
			return nil, false
		}
		blocked[name] = true
	}
	result := map[string]PiTool{}
	names := map[string]string{}
	for _, raw := range external {
		item, _ := raw.(object)
		name, _ := item["exposedName"].(string)
		server, _ := item["server"].(string)
		tool, _ := item["tool"].(string)
		if name == "" || server == "" || tool == "" {
			return nil, false
		}
		d, known := p.route.mcp[server]
		if !known || blocked[name] || (d.allowed != nil && !d.allowed[tool]) || !allocatedPiName(name, server, tool) {
			continue
		}
		if prior, exists := result[name]; exists && (prior.Server != server || names[name] != tool) {
			delete(result, name)
			blocked[name] = true
			continue
		}
		transport := "streamable-http"
		if d.legacy {
			transport = "sse"
		}
		names[name] = tool
		result[name] = PiTool{Server: server, Transport: transport}
	}
	return result, true
}

func (p *ModelProxy) ToolOrigin(engine, name string) (PiTool, bool) {
	if engine == "pi" {
		return p.PiTool(name)
	}
	if p.route == nil {
		return PiTool{}, false
	}
	var result PiTool
	for server, d := range p.route.mcp {
		for _, sep := range []string{"__", "/", "_"} {
			tool := strings.TrimPrefix(name, server+sep)
			ok := tool != name
			if !ok || tool == "" || d.allowed != nil && !d.allowed[tool] {
				continue
			}
			if result.Server != "" && result.Server != server {
				return PiTool{}, false
			}
			result = PiTool{Server: server, Transport: "streamable-http"}
			if d.legacy {
				result.Transport = "sse"
			}
			break
		}
	}
	return result, result.Server != ""
}
