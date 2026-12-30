package platform_test

import (
	"bytes"
	"context"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
)

const mountedPeer = `
import json,os,sys,pathlib
P=pathlib.Path
assert P.cwd().name=="workspace" and not os.getenv("AIDEV_ACCESS_TOKEN")
def send(**kw):print(json.dumps(kw),flush=True)
if "--mode" in sys.argv:
 root=P(sys.argv[sys.argv.index("--session-dir")+1])
 assert root.parts[-4:]==(".storage","user","pi-runtime","sessions")
 assert P(sys.argv[sys.argv.index("--append-system-prompt")+1]).read_text()=="A\n\nB"
 file=root/"session.jsonl"
 selected=False
 for line in sys.stdin:
  req=json.loads(line)
  kind=req["type"]
  if kind=="new_session":
   assert not file.exists()
   file.write_text("sid")
   selected=True
  elif kind=="switch_session":
   assert req["sessionPath"]==str(file) and file.read_text()=="sid"
   selected=True
  send(id=req["id"],type="response",command=kind,success=True,data={"sessionFile":str(file)} if selected else {})
  if kind=="prompt":
   send(type="message_update",assistantMessageEvent={"type":"text_delta","delta":"ok"})
   send(type="message_end",message={"stopReason":"stop"})
   send(type="agent_end")
   send(type="agent_settled")
else:
 if "HERMES_HOME" in os.environ:
  root=P(os.environ["HERMES_HOME"])
  assert root.name=="hermes-runtime" and (root/"SOUL.md").read_text()=="A\n\nB"
  assert (root/"plugins/aidev-observe/__init__.py").is_file()
 else:
  root=P(os.environ["XDG_DATA_HOME"])
  assert root.name=="data"
  cfg=json.loads(P(os.environ["OPENCODE_CONFIG"]).read_text())
  assert P(cfg["instructions"][0]).read_text()=="A\n\nB"
 assert root.parts[-3:-1]==(".storage","user")
 file=root/"state.db"
 for line in sys.stdin:
  req=json.loads(line)
  m=req["method"]
  v={}
  if m=="initialize":v={"protocolVersion":1}
  if m=="session/new":
   assert not file.exists()
   file.write_text("sid")
   v={"sessionId":"sid"}
  if m=="session/load":assert file.read_text()==req["params"]["sessionId"]=="sid"
  if m=="session/prompt":v={"stopReason":"end_turn"}
  send(jsonrpc="2.0",id=req["id"],result=v)
`

func TestMountedTurnRestoresAfterReopen(t *testing.T) {
	for _, engine := range []string{"opencode", "pi", "hermes"} {
		t.Run(engine, func(t *testing.T) {
			t.Setenv("AIDEV_ENGINE_UID", "")
			c, s, _ := platform.MountedEngine(t, engine)
			python, e := exec.LookPath("python3")
			if e != nil {
				t.Fatal(e)
			}
			c.Command = []string{python, "-I", "-B", "-c", mountedPeer}
			c.Timeout = 5
			for _, run := range []string{"first", "resume"} {
				j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
				if e != nil {
					t.Fatal(e)
				}
				var out bytes.Buffer
				err := acp.Chat(context.Background(), c, s, j, run, "thread", "hello", 0, &out)
				remote, e := j.RemoteSession("thread")
				j.Close()
				if err != nil || e != nil || remote == "" || !strings.Contains(out.String(), "RUN_FINISHED") {
					t.Fatalf("%s failed: %v %v", run, err, e)
				}
			}
		})
	}
}
