package platform_test

import (
	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Exercise the actual bundled extension in a separate Node process, using
// Pi's JSONL frames and a minimal registration interface instead of a model.
const piPeer = `
import fs from "node:fs";
import readline from "node:readline";
const arg=k=>process.argv[process.argv.indexOf(k)+1];
if(arg("--mode")!=="rpc"||process.env.OPENAI_API_KEY||!process.env.AIDEV_PI_TOOL_REGISTRY_URL?.startsWith("http://127.0.0.1:")||!process.argv.includes("--no-skills"))throw Error("profile");
if(process.env.TEST_PI_STARTS)fs.appendFileSync(process.env.TEST_PI_STARTS,"start\n");
const tools=new Map();
const register=(await import(arg("--extension"))).default;
const loadTools=async()=>{
 tools.clear();
 await register({on(){},registerTool(t){tools.set(t.name,t)}});
 const check=await fetch(process.env.AIDEV_PI_TOOL_REGISTRY_URL,{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
 if(check.status!==409)throw Error("extension did not report tools");
};
await loadTools();
const send=x=>console.log(JSON.stringify(x));
const file=arg("--session-dir")+"/turn.jsonl";
let selected=false;
for await(const line of readline.createInterface({input:process.stdin})){
 const req=JSON.parse(line);
 const reply=(data={},success=true)=>send({id:req.id,type:"response",command:req.type,success,data});
 if(req.type==="get_state"){reply(selected?{sessionFile:file}:{});continue}
 if(req.type==="new_session"){fs.writeFileSync(file,"new",{flag:"wx"});selected=true;await loadTools();reply();continue}
 if(req.type==="switch_session"){if(selected&&process.env.TEST_PI_STARTS)throw Error("unnecessary session rebuild");if(req.sessionPath!==file||!fs.existsSync(file))throw Error("session");selected=true;await loadTools();reply();continue}
 if(req.type==="abort"){reply();send({type:"message_end",message:{stopReason:"aborted"}});send({type:"agent_end"});continue}
 if(req.type!=="prompt"||!selected)throw Error("command");
 if(req.message.endsWith("reject")){reply({},false);continue}
 reply();
 if(req.message.endsWith("oversize")){process.stdout.write("x".repeat(16777217)+"\n");continue}
 if(req.message.endsWith("unexpected-end"))process.exit(0);
 if(req.message.endsWith("cancel")){send({type:"message_update",assistantMessageEvent:{type:"text_delta",delta:"pending"}});continue}
 if(req.message.endsWith("error")){send({type:"message_end",message:{stopReason:"error",errorMessage:"private"}});continue}
 if(req.message.endsWith("image")&&req.images?.[0]?.data!=="eA==")throw Error("image");
 const key=req.message.match(/reference_key="([0-9a-f]+)"/)[1];
 const args={query:"q",reference_key:key};
 const event={toolCallId:"call",toolName:"knowledge_retrieval"};
 send({type:"tool_execution_start",...event,args});
 const answer=await tools.get(event.toolName).execute("call",args);
 if(!answer.content[0].text.includes("引用编号：[1]"))throw Error("references");
 send({type:"tool_execution_end",...event,result:answer});
 send({type:"message_update",assistantMessageEvent:{type:"thinking_delta",delta:"thinking"}});
 send({type:"message_update",assistantMessageEvent:{type:"text_delta",delta:"done"}});
 send({type:"message_end",message:{stopReason:"length"}});
 send({type:"agent_end"});
 send({type:"agent_settled"});
 if(process.env.TEST_PI_STARTS && req.message.split("\n").at(-1)==="exit")process.exit(0);
}
`

func piSetup(t *testing.T) (platform.Config, platform.Snapshot, *journal.Journal) {
	t.Helper()
	t.Setenv("AIDEV_ENGINE_UID", "")
	c, s := platform.PiFixture(t)
	node, e := exec.LookPath("node")
	if e != nil {
		t.Fatal("Node is required for Pi extension tests")
	}
	c.Command = []string{node, "--input-type=module", "-e", piPeer, "--", "peer"}
	c.Timeout = 8
	c.EngineEnv = map[string]string{"AIDEV_PI_TOOL_REGISTRY_URL": "untrusted", "AIDEV_PI_BUILTIN_MCP": "untrusted"}
	j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(func() { j.Close() })
	return c, s, j
}
func TestPiRPCSessionAndTools(t *testing.T) {
	c, s, j := piSetup(t)
	var out bytes.Buffer
	for _, id := range []string{"one", "two", "two"} {
		out.Reset()
		if e := acp.Chat(context.Background(), c, s, j, id, "thread", "question", 0, &out); e != nil {
			t.Fatal(e)
		}
		for _, expected := range []string{"RUN_FINISHED", "knowledge_rag_result", "TOOL_CALL_RESULT", "thinking", "max_tokens", "[redacted]"} {
			if !strings.Contains(out.String(), expected) {
				t.Fatalf("missing %s", expected)
			}
		}
	}
	file, e := j.RemoteSession("thread")
	if e != nil || filepath.Base(file) != "turn.jsonl" {
		t.Fatal("session not bound")
	}
	if e = os.Rename(file, file+".moved"); e != nil {
		t.Fatal(e)
	}
	out.Reset()
	if e = acp.Chat(context.Background(), c, s, j, "third", "thread", "question", 0, &out); e != nil || !strings.Contains(out.String(), "SESSION_NOT_RECOVERABLE") {
		t.Fatal("missing file silently restarted")
	}
}
func TestPiRPCImageAndErrors(t *testing.T) {
	c, s, j := piSetup(t)
	if e := os.WriteFile(filepath.Join(s.Path, "workspace", "a.png"), []byte("x"), 0600); e != nil {
		t.Fatal(e)
	}
	turn := acp.Turn{Config: c, Snapshot: s, Journal: j, Run: "img", Thread: "thread", Text: "image", Images: []map[string]any{{"path": "a.png", "mime_type": "image/png", "filename": "a.png"}}}
	if ok, e := turn.Claim(); !ok || e != nil {
		t.Fatal(e)
	}
	if e := turn.Execute(context.Background(), func() error { return nil }); e != nil {
		t.Fatal(e)
	}
	batch, e := j.Replay("img", 0)
	if e != nil || batch[len(batch)-1].Event["type"] != "RUN_FINISHED" {
		t.Fatal("missing image")
	}
	for msg, code := range map[string]string{"reject": "pi_prompt_rejected", "error": "pi_model_error"} {
		var out bytes.Buffer
		if e = acp.Chat(context.Background(), c, s, j, msg, "thread", msg, 0, &out); e != nil || !strings.Contains(out.String(), code) || strings.Contains(out.String(), "private") {
			t.Fatal("wrong error", code)
		}
	}
}
func TestPiRPCCancel(t *testing.T) {
	c, s, j := piSetup(t)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	turn := acp.Turn{Config: c, Snapshot: s, Journal: j, Run: "cancel", Thread: "thread", Text: "cancel", Shutdown: make(chan struct{})}
	if ok, e := turn.Claim(); !ok || e != nil {
		t.Fatal(e)
	}
	e := turn.Execute(ctx, func() error {
		batch, err := j.Replay("cancel", 0)
		if len(batch) > 2 {
			cancel()
		}
		return err
	})
	if e != nil {
		t.Fatal(e)
	}
	batch, e := j.Replay("cancel", 0)
	if e != nil || batch[len(batch)-1].Event["code"] != "CANCELLED" {
		t.Fatal("abort unconfirmed")
	}
}

func TestResidentPiSession(t *testing.T) {
	c, s, j := piSetup(t)
	r := acp.NewResident(context.Background())
	defer r.Close()
	starts := filepath.Join(c.Root, "starts")
	c.EngineEnv["TEST_PI_STARTS"] = starts
	run := func(id string, n int, want string) {
		t.Helper()
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		defer cancel()
		tr := acp.Turn{Config: c, Snapshot: s, Journal: j, Thread: "thread", Run: id, Text: id, Resident: r, Shutdown: make(chan struct{})}
		if ok, e := tr.Claim(); !ok || e != nil {
			t.Fatal("claim", id, e)
		}
		err := tr.Execute(ctx, func() error {
			if id == "cancel" {
				batch, e := j.Replay(id, 0)
				if len(batch) > 2 {
					cancel()
				}
				return e
			}
			return nil
		})
		if err != nil {
			t.Fatal(id, err)
		}
		events, e := j.Replay(id, 0)
		if e != nil || len(events) == 0 {
			t.Fatal("no events")
		}
		last := events[len(events)-1].Event
		if want == "" {
			if last["type"] != "RUN_FINISHED" {
				t.Fatal("turn failed", id, last["code"])
			}
			refs := 0
			for _, event := range events {
				if event.Event["name"] == "knowledge_rag_result" {
					refs++
				}
			}
			if refs != 1 {
				t.Fatal("missing knowledge result", id)
			}
		} else if last["code"] != want {
			t.Fatal(id, last["code"])
		}
		b, e := os.ReadFile(starts)
		if e != nil || string(b) != strings.Repeat("start\n", n) {
			t.Fatal("wrong start count", id, bytes.Count(b, []byte("\n")))
		}
	}
	run("one", 1, "")
	run("two", 1, "")
	run("exit", 1, "")
	run("recovered", 2, "")
	run("cancel", 2, "CANCELLED")
	run("after-abort", 3, "")
	s.UpdateToken("new")
	run("rotated", 3, "")
	r.Close()
	run("reloaded", 4, "")
	run("oversize", 4, "pi_frame_oversized")
	run("unexpected-end", 5, "pi_exited")
	run("after-interruption", 6, "")
	file, e := j.RemoteSession("thread")
	if e != nil {
		t.Fatal(e)
	}
	if e = os.Rename(file, file+".moved"); e != nil {
		t.Fatal(e)
	}
	run("missing", 6, "SESSION_NOT_RECOVERABLE")
}

func TestResidentPiDeadline(t *testing.T) {
	c, s, j := piSetup(t)
	r := acp.NewResident(context.Background())
	defer r.Close()
	tr := acp.Turn{Config: c, Snapshot: s, Journal: j, Run: "warm", Text: "warm", Thread: "thread", Resident: r}
	run := func() {
		t.Helper()
		if ok, e := tr.Claim(); !ok || e != nil {
			t.Fatal(e)
		}
		if e := tr.Execute(context.Background(), func() error { return nil }); e != nil {
			t.Fatal(e)
		}
	}
	run()
	tr.Config.Timeout = 1
	tr.Run = "deadline"
	tr.Text = "wait-cancel"
	run()
	events, e := j.Replay(tr.Run, 0)
	if e != nil || len(events) == 0 || events[len(events)-1].Event["code"] != "timeout" {
		t.Fatal("deadline interpreted as confirmed abort")
	}
	tr.Config.Timeout = 8
	tr.Run = "restore"
	tr.Text = "ok"
	run()
	events, e = j.Replay(tr.Run, 0)
	if e != nil || len(events) == 0 || events[len(events)-1].Event["type"] != "RUN_FINISHED" {
		t.Fatal("failed to restore session after timeout")
	}
}

func TestPiToolTrace(t *testing.T) {
	c, s, j := piSetup(t)
	tr := acp.Turn{Config: c, Snapshot: s, Journal: j, Run: "trace", Thread: "thread", Text: "private question", Trace: acp.NewTurnTrace("")}
	if ok, err := tr.Claim(); !ok || err != nil {
		t.Fatal("claim")
	}
	if err := tr.Execute(context.Background(), func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	spans := tr.Spans()
	if len(spans) != 3 || spans[2]["name"] != "tool.execution" || spans[2]["parent_span_id"] != spans[1]["span_id"] || spans[2]["status"] != "OK" {
		t.Fatal("bad tool span")
	}
	attrs := spans[2]["attributes"].(record)
	if attrs["tool.name"] != "knowledge_retrieval" || attrs["mcp.server.name"] != nil || attrs["tool.input"] != nil {
		t.Fatal("unexpected tool attribution")
	}
}
