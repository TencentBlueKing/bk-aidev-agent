package platform

import (
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

const toolReport = `{"builtinTools":[],"externalTools":[{"exposedName":"docs__read","server":"docs","tool":"read"}]}`

func registryProxy(t *testing.T) *ModelProxy {
	t.Helper()
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["mcps"] = []object{{"mcp_code": "docs", "status": "ready", "url": "https://192.0.2.1/mcp", "transport": "sse", "is_selected_all": false, "selected_tools": []object{{"tool_name": "read"}}}}
		respond(w, data)
	})
	s, e := cl.Sync(context.Background())
	must(t, e)
	live, p, e := s.StartProxy(context.Background())
	must(t, e)
	t.Cleanup(p.Close)
	if live.Environment["AIDEV_PI_TOOL_REGISTRY_URL"] != "http://"+p.host+p.registry.path || len(p.registry.path) != 33 {
		t.Fatal("registry endpoint")
	}
	return p
}
func register(p *ModelProxy, body io.Reader, origin string) int {
	req := httptest.NewRequest("POST", "http://"+p.host+p.registry.path, body)
	req.Header.Set("Content-Type", "application/json")
	if origin != "" {
		req.Header.Set("Origin", origin)
	}
	w := httptest.NewRecorder()
	p.ServeHTTP(w, req)
	return w.Code
}
func TestPiRegistryWindow(t *testing.T) {
	p := registryProxy(t)
	for _, raw := range []string{"{}", `{"builtinTools":[],"externalTools":null}`, `{"builtinTools":[],"externalTools":[],"externalTools":[]}`} {
		if register(p, strings.NewReader(raw), "") != 400 {
			t.Fatal("accepted malformed report")
		}
	}
	if register(p, strings.NewReader(toolReport), "https://other") != 403 || register(p, strings.NewReader(strings.Repeat(" ", 262145)), "") != 413 {
		t.Fatal("boundary bypass")
	}
	var wg sync.WaitGroup
	codes := make(chan int, 8)
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() { defer wg.Done(); codes <- register(p, strings.NewReader(toolReport), "") }()
	}
	wg.Wait()
	close(codes)
	wins := 0
	for code := range codes {
		if code == 200 {
			wins++
		} else if code != 409 {
			t.Fatal(code)
		}
	}
	entry, ok := p.PiTool("docs__read")
	if wins != 1 || !ok || entry.Server != "docs" || entry.Transport != "sse" {
		t.Fatal("wrong accepted binding", wins)
	}
	p.BeginPiRegistration()
	p.EndPiRegistration()
	if _, ok = p.PiTool("docs__read"); ok || register(p, strings.NewReader(toolReport), "") != 409 {
		t.Fatal("stale registration")
	}
}
func TestPiRegistryDelayedBody(t *testing.T) {
	p := registryProxy(t)
	r, w := io.Pipe()
	done := make(chan int, 1)
	go func() { done <- register(p, r, "") }()
	_, err := io.WriteString(w, toolReport[:1])
	must(t, err)
	p.EndPiRegistration()
	p.BeginPiRegistration()
	_, err = io.WriteString(w, toolReport[1:])
	must(t, err)
	w.Close()
	if <-done != 409 || register(p, strings.NewReader(toolReport), "") != 200 {
		t.Fatal("overwrote new registration")
	}
}
func TestPiRegistryAttribution(t *testing.T) {
	p := registryProxy(t)
	alias := fmt.Sprintf("mcp_%x", sha256.Sum256([]byte("docs\x00read")))[:12] + "__read"
	for _, name := range []string{alias, alias + "_1", "docs__read"} {
		if !allocatedPiName(name, "docs", "read") {
			t.Fatal("lost valid alias")
		}
	}
	if allocatedPiName(alias+"_0", "docs", "read") {
		t.Fatal("zero suffix")
	}
	report := object{"builtinTools": []any{"docs__read"}, "externalTools": []any{
		object{"server": "docs", "tool": "read", "exposedName": "docs__read"},
		object{"server": "docs", "tool": "read", "exposedName": "bash"},
		object{"server": "docs", "tool": "write", "exposedName": "docs__write"},
		object{"server": "docs", "tool": "read", "exposedName": "not_allocated"},
		object{"server": "missing", "tool": "read", "exposedName": "missing__read"},
		object{"server": "docs", "tool": "read", "exposedName": alias},
	}}
	result, ok := p.resolvePiTools(report)
	if !ok || len(result) != 1 || result[alias].Server != "docs" {
		t.Fatal("unverified attribution")
	}
	report["builtinTools"] = make([]any, 2049)
	if _, ok := p.resolvePiTools(report); ok {
		t.Fatal("too many tools")
	}
}
