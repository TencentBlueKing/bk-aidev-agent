package platform_test

import (
	"bytes"
	"database/sql"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

type recordMap = map[string]any

func requirePeer(ok bool) {
	if !ok {
		os.Exit(71)
	}
}
func peerFile(path string) string { b, e := os.ReadFile(path); requirePeer(e == nil); return string(b) }
func peerConfig(path string) recordMap {
	var cfg recordMap
	requirePeer(json.Unmarshal([]byte(peerFile(path)), &cfg) == nil)
	return cfg
}
func runEngineFixture() {
	if len(os.Args) < 2 {
		return
	}
	home := os.Getenv("HERMES_HOME")
	switch os.Args[1] {
	case "gateway", "sessions":
		if home == "" {
			return
		}
		hermesGateway(home)
	case "mounted-peer", "hermes-peer", "hermes-affinity":
		for _, key := range []string{"AIDEV_HERMES_BUILTIN_MCP", "AIDEV_ACCESS_TOKEN", "OPENAI_API_KEY", "AIDEV_HERMES_APP_AUTH", "AIDEV_HERMES_MODEL_TOKEN", "HERMES_TUI_GATEWAY_URL"} {
			requirePeer(os.Getenv(key) == "")
		}
		for i, arg := range os.Args {
			if arg == "--session-dir" {
				piSession(os.Args[i+1])
				os.Exit(0)
			}
		}
		acpSession(home, os.Args[1])
	default:
		return
	}
	os.Exit(0)
}
func hermesGateway(home string) {
	if os.Args[1] == "sessions" {
		_, err := os.Stat(filepath.Join(home, "state.db"))
		requirePeer(err == nil)
		return
	}
	f, e := os.OpenFile(filepath.Join(home, "starts"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0600)
	requirePeer(e == nil)
	f.WriteString("start\n")
	f.Close()
	syscall.Umask(0077)
	l, e := net.Listen("unix", filepath.Join(home, "gateway.sock"))
	requirePeer(e == nil)
	for {
		c, e := l.Accept()
		requirePeer(e == nil)
		var q recordMap
		requirePeer(json.NewDecoder(c).Decode(&q) == nil && q["verb"] == "status" && q["protocol"] == float64(1))
		if os.Remove(filepath.Join(home, "exit")) == nil {
			os.Exit(3)
		}
		json.NewEncoder(c).Encode(recordMap{"protocol": 1, "id": 1, "ok": true, "result": recordMap{"answering_pid": os.Getpid(), "gateway_state": "running"}})
		c.Close()
	}
}
func sendPeer(v recordMap) { requirePeer(json.NewEncoder(os.Stdout).Encode(v) == nil) }
func saveSession(file string) {
	_, e := os.Stat(file)
	requirePeer(os.IsNotExist(e) && os.WriteFile(file, []byte("sid"), 0600) == nil)
}
func piSession(root string) {
	requirePeer(strings.HasSuffix(root, "/.storage/user/pi-runtime/sessions"))
	for i, a := range os.Args {
		if a == "--append-system-prompt" {
			requirePeer(peerFile(os.Args[i+1]) == "A\n\nB")
		}
	}
	file := filepath.Join(root, "session.jsonl")
	d := json.NewDecoder(os.Stdin)
	data := recordMap{}
	for {
		var q recordMap
		if d.Decode(&q) != nil {
			return
		}
		kind := q["type"]
		switch kind {
		case "new_session":
			saveSession(file)
			data["sessionFile"] = file
		case "switch_session":
			requirePeer(q["sessionPath"] == file && peerFile(file) == "sid")
			data["sessionFile"] = file
		}
		sendPeer(recordMap{"id": q["id"], "type": "response", "command": kind, "success": true, "data": data})
		if kind == "prompt" {
			sendPeer(recordMap{"type": "message_update", "assistantMessageEvent": recordMap{"type": "text_delta", "delta": "ok"}})
			sendPeer(recordMap{"type": "message_end", "message": recordMap{"stopReason": "stop"}})
			sendPeer(recordMap{"type": "agent_end"})
			sendPeer(recordMap{"type": "agent_settled"})
		}
	}
}
func acpSession(home, mode string) {
	mounted := mode == "mounted-peer"
	if home == "" {
		home = os.Getenv("XDG_DATA_HOME")
		cfg := peerConfig(os.Getenv("OPENCODE_CONFIG"))
		requirePeer(peerFile(cfg["instructions"].([]any)[0].(string)) == "A\n\nB")
	} else {
		requirePeer(peerFile(filepath.Join(home, "SOUL.md")) == "A\n\nB")
	}
	if mounted {
		requirePeer(filepath.Base(filepath.Dir(home)) == "user" && filepath.Base(filepath.Dir(filepath.Dir(home))) == ".storage")
	}
	file := filepath.Join(home, "state.db")
	if mode == "hermes-affinity" {
		file += ".fixture"
	}
	d := json.NewDecoder(os.Stdin)
	ready := mounted
	var request func(recordMap)
	if !mounted {
		request = hermesClient(home, mode)
	}
	for {
		var q recordMap
		if d.Decode(&q) != nil {
			return
		}
		params, _ := q["params"].(recordMap)
		result := recordMap{}
		switch q["method"] {
		case "initialize":
			result["protocolVersion"] = 1
		case "session/new":
			saveSession(file)
			result["sessionId"] = "sid"
			ready = true
		case "session/load":
			requirePeer(peerFile(file) == "sid" && params["sessionId"] == "sid")
			if !mounted {
				model := "stale"
				if os.Getenv("TEST_SAME_MODEL") != "" {
					model = "primary"
				}
				result["configOptions"] = []recordMap{{"id": "model", "currentValue": model}}
			}
		case "session/set_config_option":
			requirePeer(params["configId"] == "model" && params["value"] == "custom:bkaidev:primary" && params["sessionId"] == "sid")
			ready = os.Getenv("TEST_REFUSE_REBIND") == ""
			model := "primary"
			if !ready {
				model = "other"
			}
			result["configOptions"] = []recordMap{{"id": "model", "currentValue": model}}
		case "session/prompt":
			requirePeer(ready && params["sessionId"] == "sid")
			if !mounted {
				request(params)
				sendPeer(recordMap{"jsonrpc": "2.0", "method": "session/update", "params": recordMap{"sessionId": "sid", "update": recordMap{"sessionUpdate": "agent_message_chunk", "content": recordMap{"type": "text", "text": "hermes-answer"}}}})
			}
			result["stopReason"] = "end_turn"
		}
		sendPeer(recordMap{"jsonrpc": "2.0", "id": q["id"], "result": result})
	}
}
func hermesClient(home, mode string) func(recordMap) {
	cfg := peerConfig(filepath.Join(home, "config.yaml"))
	requirePeer(cfg["mcp_servers"].(recordMap)["aidev_runtime"] == nil)
	return func(params recordMap) {
		hint := "sid"
		if mode == "hermes-affinity" {
			db, e := sql.Open("sqlite3", filepath.Join(home, "state.db"))
			requirePeer(e == nil)
			_, e = db.Exec("CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,source TEXT,session_key TEXT,parent_session_id TEXT,model_config TEXT);CREATE TABLE IF NOT EXISTS conversation_generations(source TEXT,session_key TEXT,generation INTEGER);INSERT OR REPLACE INTO sessions VALUES('sid','acp','agent:main:local:dm:sid',NULL,NULL)")
			requirePeer(e == nil)
			db.Close()
			hint = "gwk_e23a1c08d5768fd38e97d0e1"
		}
		api := cfg["providers"].(recordMap)["bkaidev"].(recordMap)["api"].(string)
		text := params["prompt"].([]any)[0].(recordMap)["text"]
		body, _ := json.Marshal(recordMap{"model": "primary", "messages": []recordMap{{"role": "user", "content": text}}})
		req, _ := http.NewRequest("POST", api+"/chat/completions", bytes.NewReader(body))
		req.Header.Set("X-AIDev-Hermes-Session", hint)
		res, e := http.DefaultClient.Do(req)
		requirePeer(e == nil)
		defer res.Body.Close()
		var reply recordMap
		requirePeer(json.NewDecoder(res.Body).Decode(&reply) == nil && reply["ok"] == true)
	}
}
