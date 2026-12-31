package platform_test

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
)

type record = map[string]any

func toolRequest(t *testing.T, endpoint, sid, method string, params record) (string, string) {
	t.Helper()
	b, err := json.Marshal(record{"jsonrpc": "2.0", "method": method, "id": 1, "params": params})
	if err != nil {
		t.Fatal(err)
	}
	req, err := http.NewRequest("POST", endpoint, bytes.NewReader(b))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Content-Type", "application/json")
	if sid != "" {
		req.Header.Set("Mcp-Session-Id", sid)
	}
	resp, err := (&http.Client{Timeout: 4 * time.Second}).Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil || resp.StatusCode != 200 {
		t.Fatal("failed MCP request")
	}
	return resp.Header.Get("Mcp-Session-Id"), string(raw)
}
func knowledgePeer(t *testing.T) {
	b, e := os.ReadFile(os.Getenv("OPENCODE_CONFIG"))
	if e != nil {
		t.Fatal(e)
	}
	var config record
	if json.Unmarshal(b, &config) != nil {
		t.Fatal("invalid profile")
	}
	endpoint := config["mcp"].(record)["servers"].(record)["aidev_runtime"].(record)["url"].(string)
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	var sid string
	for {
		var req record
		if in.Decode(&req) != nil {
			return
		}
		result := record{}
		switch req["method"] {
		case "initialize":
			sid, _ = toolRequest(t, endpoint, "", "initialize", record{})
			_, list := toolRequest(t, endpoint, sid, "tools/list", record{})
			if !strings.Contains(list, "reference_key") {
				t.Fatal("missing binding")
			}
			result["protocolVersion"] = 1
		case "session/new":
			result["sessionId"] = "session"
		case "session/prompt":
			text := req["params"].(record)["prompt"].([]any)[0].(record)["text"].(string)
			match := regexp.MustCompile(`reference_key="([0-9a-f]{16})"`).FindStringSubmatch(text)
			if match == nil || !strings.HasSuffix(text, "\n\nquestion") {
				t.Fatal("missing prompt")
			}
			params := record{"name": "knowledge_retrieval", "arguments": record{"query": "topic", "reference_key": match[1]}}
			_, reply := toolRequest(t, endpoint, sid, "tools/call", params)
			if !strings.Contains(reply, "引用编号：[1]") {
				t.Fatal("no citation")
			}
			update := record{"sessionUpdate": "tool_call", "toolCallId": "lookup", "status": "completed", "rawInput": params}
			out.Encode(record{"jsonrpc": "2.0", "method": "session/update", "params": record{"sessionId": "session", "update": update}})
			result["stopReason"] = "end_turn"
		default:
			t.Fatal("unexpected command")
		}
		out.Encode(record{"jsonrpc": "2.0", "id": req["id"], "result": result})
	}
}
func TestACPReferenceReplay(t *testing.T) {
	if os.Getenv("TEST_REFERENCE_PEER") == "1" {
		knowledgePeer(t)
		return
	}
	t.Setenv("AIDEV_ENGINE_UID", "")
	var calls int32
	c, s := platform.KnowledgeFixture(t, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		if !strings.HasSuffix(r.URL.Path, "/knowledgebase/query/") {
			t.Error("wrong endpoint")
		}
		json.NewEncoder(w).Encode(record{"result": true, "data": record{"knowledge_content": []string{"来源链接：https://docs/a"}, "reference_documents": []record{{"path": "https://docs/a", "title": "Source"}}}})
	})
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	c.Command = []string{exe, "-test.run=^TestACPReferenceReplay$"}
	c.EngineEnv = map[string]string{"TEST_REFERENCE_PEER": "1"}
	c.Timeout = 10
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	var out bytes.Buffer
	run := func() {
		if err := acp.Chat(context.Background(), c, s, j, "r", "t", "question", 0, &out); err != nil {
			t.Fatal(err)
		}
	}
	run()
	first := out.String()
	if !strings.Contains(first, "RUN_FINISHED") || !strings.Contains(first, "[redacted]") {
		t.Fatal("prompt failed or tool echo exposed")
	}
	batch, err := j.Replay("r", 0)
	if err != nil || len(batch) < 5 {
		t.Fatal("missing events")
	}
	for i, name := range []string{"knowledge_rag_start", "knowledge_rag_result", "knowledge_rag_end"} {
		if batch[i+1].Event["name"] != name {
			t.Fatal("incorrect event order")
		}
	}
	out.Reset()
	run()
	if first != out.String() || atomic.LoadInt32(&calls) != 1 {
		t.Fatal("request replay changed output or repeated retrieval")
	}
}
