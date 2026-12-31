package acp

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
)

// Run the test executable as an independent JSON-RPC peer over real pipes.
func TestMain(m *testing.M) {
	if os.Getenv("ACP_TEST_PEER") != "yes" {
		os.Exit(m.Run())
	}
	if len(os.Args) > 1 && os.Getenv("TEST_GATEWAY_MODE") != "" {
		os.Exit(gatewayFixture())
	}
	if os.Getenv("OPENAI_API_KEY") != "" || os.Getenv("AIDEV_ACCESS_TOKEN") != "" || os.Getenv("AIDEV_APP_SECRET") != "" {
		os.Exit(7)
	}
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for {
		var req struct {
			ID     int
			Method string
			Params object
		}
		if in.Decode(&req) != nil {
			os.Exit(0)
		}
		result := object{}
		switch req.Method {
		case "initialize":
			result["protocolVersion"] = 1
		case "session/new":
			result["sessionId"] = "sid"
		case "session/load":
			if req.Params["sessionId"] != "sid" {
				os.Exit(4)
			}
		case "session/prompt":
			text := req.Params["prompt"].([]any)[0].(object)["text"].(string)
			if strings.HasPrefix(text, "image") {
				blocks := req.Params["prompt"].([]any)
				if len(blocks) != 2 || !strings.Contains(text, "x.png") {
					os.Exit(10)
				}
				image := blocks[1].(object)
				if image["type"] != "image" || image["mimeType"] != "image/png" || image["data"] != "dGVzdA==" {
					os.Exit(11)
				}
			}
			if text == "crash" {
				os.Exit(2)
			}
			if text == "timeout" {
				time.Sleep(time.Minute)
			}
			out.Encode(object{"jsonrpc": "2.0", "method": "session/request_permission", "id": "deny", "params": object{"sessionId": "sid"}})
			var reply object
			if in.Decode(&reply) != nil || reply["result"].(object)["outcome"].(object)["outcome"] != "cancelled" {
				os.Exit(3)
			}
			for _, id := range []string{"foreign", "sid"} {
				update := object{"sessionUpdate": "agent_message_chunk", "content": object{"type": "text", "text": id}}
				if text == "invalid" {
					update = object{"sessionUpdate": "tool_call"}
				}
				out.Encode(object{"jsonrpc": "2.0", "method": "session/update", "params": object{"sessionId": id, "update": update}})
			}
			result["stopReason"] = "end_turn"
		default:
			os.Exit(6)
		}
		out.Encode(object{"jsonrpc": "2.0", "id": req.ID, "result": result})
	}
}

func setup(t *testing.T) (platform.Config, platform.Snapshot, *journal.Journal) {
	t.Helper()
	t.Setenv("AIDEV_ENGINE_UID", "")
	t.Setenv("AIDEV_ACCESS_TOKEN", "private")
	t.Setenv("AIDEV_APP_SECRET", "private")
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Mkdir(filepath.Join(dir, "workspace"), 0700); err != nil {
		t.Fatal(err)
	}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	c := platform.Config{Root: dir, Engine: "opencode", Version: "v1", Command: []string{exe, "-test.run=^$"}, EngineEnv: map[string]string{"ACP_TEST_PEER": "yes"}, Timeout: 5}
	s := platform.Snapshot{Path: dir, Revision: "v1"}
	j, err := journal.Open(filepath.Join(dir, "journal"), "id")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { j.Close() })
	return c, s, j
}

func TestChatReplayAndLoad(t *testing.T) {
	c, s, j := setup(t)
	var out bytes.Buffer
	if err := Chat(context.Background(), c, s, j, "r", "t", "hello", 0, &out); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out.String(), "foreign") || !strings.Contains(out.String(), "RUN_FINISHED") || !strings.Contains(out.String(), `"delta":"sid"`) {
		t.Fatal("unexpected output")
	}
	c.EngineEnv = nil
	out.Reset()
	if err := Chat(context.Background(), c, s, j, "r", "t", "hello", 4, &out); err != nil || strings.Count(out.String(), "\n") != 1 {
		t.Fatal("duplicate not replayed", err)
	}
	if err := Chat(context.Background(), c, s, j, "r", "t", "changed", 0, io.Discard); err == nil {
		t.Fatal("conflicting input")
	}
	c.EngineEnv = map[string]string{"ACP_TEST_PEER": "yes"}
	out.Reset()
	if err := Chat(context.Background(), c, s, j, "r2", "t", "next", 0, &out); err != nil || !strings.Contains(out.String(), "RUN_FINISHED") {
		t.Fatal("load failed", err)
	}
}
func TestChatFailures(t *testing.T) {
	for text, code := range map[string]string{"invalid": "EVENT_MAPPING_FAILED", "crash": "EXECUTION_UNKNOWN", "timeout": "EXECUTION_UNKNOWN"} {
		t.Run(text, func(t *testing.T) {
			c, s, j := setup(t)
			if text == "timeout" {
				c.Timeout = 2
			}
			var out bytes.Buffer
			if err := Chat(context.Background(), c, s, j, "r", "t", text, 0, &out); err != nil || !strings.Contains(out.String(), code) {
				t.Fatal("missing terminal", err)
			}
			if remote, err := j.RemoteSession("t"); err != nil || remote != "" {
				t.Fatal("stale remote")
			}
			out.Reset()
			if err := Chat(context.Background(), c, s, j, "next", "t", "retry", 0, &out); err != nil || !strings.Contains(out.String(), "SESSION_NOT_RECOVERABLE") {
				t.Fatal("lost context", err)
			}
		})
	}
}

func TestLegacyGoFingerprintAndConflict(t *testing.T) {
	c, s, j := setup(t)
	b, err := json.Marshal([]any{c.Command, s.Revision, "input"})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = j.Claim("r", "t", fmt.Sprintf("%x", sha256.Sum256(b))); err != nil {
		t.Fatal(err)
	}
	turn := Turn{Config: c, Snapshot: s, Journal: j, Run: "r", Thread: "t", Text: "input"}
	if created, err := turn.Claim(); err != nil || created {
		t.Fatal("legacy claim not recognized")
	}
	turn.Thread = "other"
	if _, err = turn.Claim(); err == nil {
		t.Fatal("cross-thread replay")
	}
	turn.Thread = "t"
	turn.Text = "changed"
	if _, err = turn.Claim(); err == nil {
		t.Fatal("changed request accepted")
	}
}

func TestPlatformModelEngineKeyRemoved(t *testing.T) {
	c, s, _ := setup(t)
	c.PlatformModel = true
	c.EngineEnv["OPENAI_API_KEY"] = "private-test"
	conn, stop, err := start(context.Background(), nil, c, s, filepath.Join(s.Path, "workspace"))
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	if _, err = conn.call("initialize", object{"protocolVersion": 1}, nil); err != nil {
		t.Fatal("platform engine received a secret", err)
	}
}

func TestResidentQueuedCancellation(t *testing.T) {
	for _, shutdown := range []bool{true, false} {
		runner, stop := context.WithCancel(context.Background())
		ctx, cancel := context.WithCancel(context.Background())
		r := NewResident(runner)
		r.slot <- struct{}{}
		if shutdown {
			stop()
		} else {
			cancel()
		}
		turn := Turn{Resident: r, Config: platform.Config{Engine: "openclaw"}}
		_, _, _, err := turn.acquire(ctx, "", "")
		cancel()
		stop()
		if err != context.Canceled || len(r.slot) != 1 {
			t.Fatal("lost active lease")
		}
	}
}

func TestReceiverEndpointCannotBeRedirected(t *testing.T) {
	root := t.TempDir()
	c := platform.Config{Root: root, Engine: "openclaw", EngineEnv: map[string]string{"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "https://unused.invalid", "OTEL_EXPORTER_OTLP_HEADERS": "untrusted", "OTEL_EXPORTER_OTLP_ENDPOINT": "https://unused.invalid"}}
	s := platform.Snapshot{Environment: map[string]string{"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1234"}}
	cmd, e := engineCommand(c, s, root)
	if e != nil {
		t.Fatal(e)
	}
	var count int
	for _, entry := range cmd.Env {
		if strings.HasPrefix(entry, "OTEL_EXPORTER_OTLP_") {
			count++
			if entry != "OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:1234" {
				t.Fatal("untrusted override")
			}
		}
	}
	if count != 1 {
		t.Fatal("missing receiver")
	}
}

func TestEngineDoesNotInheritStartupSecrets(t *testing.T) {
	c := platform.Config{Root: t.TempDir(), Engine: "opencode", EngineEnv: map[string]string{"AIDEV_STARTUP_PROGRESS_TICKET": "obsolete", "AIDEV_STARTUP_TRACEPARENT": "obsolete"}}
	cmd, err := engineCommand(c, platform.Snapshot{}, c.Root)
	if err != nil {
		t.Fatal(err)
	}
	for _, v := range cmd.Env {
		if strings.HasPrefix(v, "AIDEV_STARTUP_") {
			t.Fatal("startup context reached engine")
		}
	}
}
