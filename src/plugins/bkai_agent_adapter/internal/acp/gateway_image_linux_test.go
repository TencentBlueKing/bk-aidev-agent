//go:build engineimage

package acp

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
)

// The endpoint is a protocol fixture. It never receives a platform token.
func TestGatewayImageAttribution(t *testing.T) {
	for _, mode := range []string{"direct", "search", "code", "renamed"} {
		t.Run(mode, func(t *testing.T) { gatewayImageMode(t, mode) })
	}
}
func gatewayImageMode(t *testing.T, mode string) {
	serverName := "demo"
	if mode == "renamed" {
		serverName = "7-demo"
	}
	t.Setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", "12")
	t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "0")
	t.Setenv("AIDEV_ENGINE_UID", "")
	ctx, cancel := context.WithTimeout(context.Background(), 65*time.Second)
	defer cancel()
	root := t.TempDir()
	var mu sync.Mutex
	var initN, listN, nTools int
	var count, tagged, tools, toolTags int
	var advertised bool
	searched := map[string]bool{}
	var scope *platform.GatewayScope
	expected := map[string][2]string{}
	used := map[string]bool{}
	seen := make(map[string]bool)
	gate := make(chan struct{})
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body object
		if r.Method != "POST" || json.NewDecoder(r.Body).Decode(&body) != nil {
			w.WriteHeader(405)
			return
		}
		trace := r.Header.Get("Traceparent")
		if r.URL.Path == "/mcp" {
			w.Header().Set("Content-Type", "application/json")
			var result any
			switch body["method"] {
			case "initialize":
				mu.Lock()
				initN++
				mu.Unlock()
				result = object{"protocolVersion": body["params"].(object)["protocolVersion"], "capabilities": object{"tools": object{}}, "serverInfo": object{"name": "demo", "version": "1.0"}}
			case "tools/list":
				mu.Lock()
				listN++
				mu.Unlock()
				result = object{"tools": []any{object{"name": "probe", "description": "local probe", "inputSchema": object{"type": "object", "properties": object{"label": object{"type": "string"}}}}}}
			case "tools/call":
				mu.Lock()
				tools++
				params, _ := body["params"].(object)
				args, _ := params["arguments"].(object)
				label, _ := args["label"].(string)
				proof, _ := args["__aidev_scope"].(string)
				want := expected[label]
				if !used[label] && scope.Matches(want[0], want[1], proof) {
					used[label] = true
					toolTags++
				}
				mu.Unlock()
				result = object{"content": []object{{"type": "text", "text": "done"}}}
			default:
				w.WriteHeader(202)
				return
			}
			json.NewEncoder(w).Encode(object{"jsonrpc": "2.0", "id": body["id"], "result": result})
			return
		}
		if r.URL.Path != "/v1/chat/completions" {
			w.WriteHeader(404)
			return
		}
		data, _ := json.Marshal(body["messages"])
		key := ""
		for _, label := range []string{"turn-one", "turn-two", "turn-three"} {
			if strings.Contains(string(data), label) {
				key = label
			}
		}
		mu.Lock()
		count++
		if want, ok := expected[key]; ok && strings.HasPrefix(trace, want[1][:36]) {
			tagged++
		}
		first := !seen[key] && key != ""
		if first {
			seen[key] = true
			if len(seen) == 2 {
				close(gate)
			}
		}
		all, _ := body["tools"].([]any)
		nTools = len(all)
		tool := ""
		want := "demo__probe"
		switch mode {
		case "renamed":
			want = "mcp-7-demo__probe"
		case "search":
			want = "tool_search"
			if !first && !searched[key] && strings.Contains(string(data), "demo__probe") {
				searched[key] = true
				want = "dispatch_action"
				first = true
			}
		case "code":
			want = "exec"
		}
		for _, entry := range all {
			f, _ := entry.(object)["function"].(object)
			if f["name"] == want {
				tool = want
				advertised = true
			}
		}
		mu.Unlock()
		select {
		case <-gate:
		case <-time.After(12 * time.Second):
			t.Error("gateway serialized the two sessions")
		}
		finish := "stop"
		delta := object{"role": "assistant", "content": "complete"}
		if tool != "" && first {
			finish = "tool_calls"
			args := object{"label": key}
			switch mode {
			case "search":
				if tool == "tool_search" {
					args = object{"query": "probe"}
				} else {
					args = object{"id": "mcp:demo:demo__probe", "args": args}
				}
			case "code":
				args = object{"code": fmt.Sprintf(`return await MCP.demo.probe({label:%q});`, key)}
			}
			raw, _ := json.Marshal(args)
			delta = object{"role": "assistant", "tool_calls": []object{{"index": 0, "type": "function", "id": "call-" + tool, "function": object{"name": tool, "arguments": string(raw)}}}}
		}
		w.Header().Set("Content-Type", "text/event-stream")
		for _, choice := range []object{{"index": 0, "delta": delta}, {"index": 0, "delta": object{}, "finish_reason": finish}} {
			b, _ := json.Marshal(object{"id": "chatcmpl-test", "created": 1, "object": "chat.completion.chunk", "model": "local", "choices": []object{choice}})
			fmt.Fprintf(w, "data: %s\n\n", b)
		}
		fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer server.Close()
	cfg := object{"gateway": object{"mode": "local", "reload": object{"mode": "hybrid"}, "controlUi": object{"enabled": false}}, "agents": object{"defaults": object{"model": "demo/local", "workspace": root, "skipBootstrap": true, "maxConcurrent": 4}}, "models": object{"providers": object{"demo": object{"baseUrl": server.URL + "/v1", "apiKey": "fixture", "api": "openai-completions", "models": []object{{"id": "local", "name": "local", "input": []string{"text"}}}}}}, "mcp": object{"servers": object{serverName: object{"url": server.URL + "/mcp", "transport": "streamable-http", "headers": object{}}}}}
	cfg["tools"] = object{"profile": "full", "toolSearch": mode == "search", "codeMode": mode == "code", "allow": []string{"bundle-mcp"}}
	scope, e := platform.InstallGatewayScope(cfg, root, []string{serverName})
	if e != nil {
		t.Fatal(e)
	}
	b, e := json.Marshal(cfg)
	if e != nil {
		t.Fatal(e)
	}
	path := filepath.Join(root, "openclaw.json")
	if e = os.WriteFile(path, b, 0600); e != nil {
		t.Fatal(e)
	}
	token := strings.Repeat("a", 43)
	c := platform.Config{Engine: "openclaw", Root: root}
	s := platform.Snapshot{Environment: map[string]string{"OPENCLAW_CONFIG_PATH": path, "OPENCLAW_STATE_DIR": filepath.Join(root, "state"), "OPENCLAW_GATEWAY_TOKEN": token}}
	cmd, e := engineCommand(c, s, root)
	if e != nil {
		t.Fatal(e)
	}
	p, e := openclaw.Launch(ctx, cmd.Env, root, token, false)
	if e != nil {
		t.Fatal("gateway", e)
	}
	defer p.Close()
	done := make(chan bool, 2)
	for i, label := range []string{"turn-one", "turn-two", "turn-three"} {
		if i == 2 {
			a, b := <-done, <-done
			if !a || !b {
				t.Fatal("initial calls failed")
			}
			delete(cfg, "plugins")
			next, err := platform.InstallGatewayScope(cfg, t.TempDir(), []string{serverName})
			if err != nil {
				t.Fatal(err)
			}
			raw, err := json.Marshal(cfg)
			if err != nil {
				t.Fatal(err)
			}
			err = p.Reload(ctx, func() (bool, error) {
				tmp := path + ".next"
				if err := os.WriteFile(tmp, raw, 0600); err != nil {
					return false, err
				}
				return true, os.Rename(tmp, path)
			}, root, false)
			if err != nil {
				t.Fatal("reload", err)
			}
			mu.Lock()
			scope = next
			mu.Unlock()
		}
		client, e := p.Connect(ctx)
		if e != nil {
			t.Fatal(e)
		}
		defer client.Close()
		session, e := client.Select(ctx, root, "")
		if e != nil {
			t.Fatal(e)
		}
		parent := "00-" + strings.Repeat(fmt.Sprint(i+1), 32) + "-aaaaaaaaaaaaaaaa-0" + fmt.Sprint(i%2)
		mu.Lock()
		expected[label] = [2]string{session, parent}
		mu.Unlock()
		go func(client *openclaw.Client, label, parent string) {
			reason, err := client.PromptWithParent(ctx, nil, []object{{"type": "text", "text": label}}, func(object) error { return nil }, parent)
			done <- err == nil && reason == "end_turn"
		}(client, label, parent)
	}
	third := <-done
	mu.Lock()
	defer mu.Unlock()
	t.Logf("initialize=%d list=%d nTools=%d", initN, listN, nTools)
	t.Logf("model=%d tagged=%d turns=%d advertised=%v tools=%d toolTags=%d", count, tagged, len(seen), advertised, tools, toolTags)
	if mode == "search" && (len(searched) != 3 || count != 9) {
		t.Fatal("incomplete search results")
	}
	if !third || len(seen) != 3 || count < 6 || tools != 3 || tagged != count || toolTags != tools {
		t.Fatal("missing concurrent attribution")
	}
}
