package platform

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os/exec"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestGatewayScopeRouting(t *testing.T) {
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	_, s := OpenClawFixture(t)
	var calls int32
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		raw, err := io.ReadAll(r.Body)
		got, e := parsePayload(raw)
		want, _ := parsePayload([]byte(rpcCall))
		if err != nil || e != nil || !reflect.DeepEqual(got, want) {
			t.Error("unexpected upstream parameters")
		}
		w.WriteHeader(200)
	}))
	defer up.Close()
	s.route.mcp = map[string]destination{"docs": {target: up.URL}}
	s.route.transport = up.Client().Transport
	active, p, err := s.StartProxy(context.Background())
	must(t, err)
	defer p.Close()
	cfg, err := readProfile(p.dir, "openclaw.json")
	must(t, err)
	raw, _ := json.Marshal(cfg)
	if p.scope == nil || !strings.Contains(string(raw), scopePlugin) || strings.Contains(string(raw), p.scope.key) || active.Environment["OPENCLAW_CONFIG_PATH"] == "" {
		t.Fatal("plugin installation")
	}
	at := section(section(section(cfg, "mcp"), "servers"), "docs")["url"].(string)
	a, b := p.GatewayTurn(), p.GatewayTurn()
	a.BindTrace("one", traceA)
	b.BindTrace("two", traceB)
	call := func(proof string) string {
		return strings.Replace(rpcCall, `"id":1`, `"id":1,"__aidev_scope":"`+proof+`"`, 1)
	}
	request := func(body, trace string, status int) {
		t.Helper()
		req := httptest.NewRequest("POST", at, strings.NewReader(body))
		if trace != "" {
			req.Header.Set("Traceparent", trace)
		}
		w := httptest.NewRecorder()
		p.ServeHTTP(w, req)
		if w.Code != status {
			t.Fatalf("status %d expected %d", w.Code, status)
		}
	}
	one, two := call(p.scope.proof("one", traceA)), call(p.scope.proof("two", traceB))
	request(rpcCall, "", 403)
	request(one, "", 200)
	request(two, traceB, 200)
	request(one, traceB, 403)
	request(call(p.scope.proof("two", traceA)), "", 403)
	request(call(strings.Repeat("0", 64)), "", 403)
	request(call(""), "", 403)
	request("["+one+","+two+"]", "", 403)
	request("["+one+","+rpcCall+"]", "", 403)
	p.ReleaseGatewayTurn(a)
	request(one, "", 403)
	request(two, "", 200)
	p.ReleaseGatewayTurn(b)
	c := p.GatewayTurn()
	c.BindTrace("one", traceB)
	request(one, "", 403)
	request(call(p.scope.proof("one", traceB)), "", 200)
	if atomic.LoadInt32(&calls) != 4 {
		t.Error("unexpected upstream count")
	}
}
func TestGatewayScopeDoesNotEnableUnrelatedPlugins(t *testing.T) {
	cfg := object{"plugins": object{"allow": []any{"existing"}}}
	g, e := InstallGatewayScope(cfg, t.TempDir(), []string{"docs"})
	must(t, e)
	if !reflect.DeepEqual(section(cfg, "plugins")["allow"], []any{"existing", scopePlugin}) {
		t.Fatal("changed allow list")
	}
	other, e := InstallGatewayScope(object{}, t.TempDir(), []string{"docs"})
	must(t, e)
	if other.Matches("s", traceA, g.proof("s", traceA)) {
		t.Fatal("cross-profile tag accepted")
	}
}

// Exercise the actual emitted ES module, including collision handling at
// the 30-character boundary and the hook's reserved-argument guard.
func TestScopePluginServerNames(t *testing.T) {
	dir := t.TempDir()
	long := strings.Repeat("a", 30)
	servers := []string{"7.docs", "7-docs", "aB", "Ab", long + "1", long + "2", "hello🌐", "internal"}
	scope, err := InstallGatewayScope(object{}, dir, servers)
	must(t, err)
	input := []string{"mcp-7-docs__x", "mcp-7-docs-2__x", "ab__x", "AB-2__x", long + "__x", long[:28] + "-2__x", "hello--__x", "internal__x"}
	names, err := json.Marshal(input)
	must(t, err)
	script := `
 import plugin from './aidev-mcp-scope/index.js';
 import assert from 'node:assert/strict';
 let hook;
 plugin.register({on(event, fn){assert.equal(event,'before_tool_call');hook=fn;}});
 const ctx={sessionKey:'agent:main:acp-bridge:turn',trace:{traceId:'1'.repeat(32)}};
 const tags=[];
 for (const toolName of ` + string(names) + `){
   const params=Object.freeze({label:'original'});
   const result=hook({toolName,params},ctx);
   assert.equal(result.params.label,'original');
   tags.push(result.params.__aidev_scope);
   assert.equal(hook({toolName,params:result.params},ctx).block,true);
   assert.equal(hook({toolName,params},{sessionKey:'other'}).block,true);
 }
 for (const toolName of ['internal_x','outside__x','dispatch_action','exec','mcp-7-docs-3__x']){
   assert.equal(hook({toolName,params:{}},ctx),undefined);
 }
 process.stdout.write(JSON.stringify(tags));
 `
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "node", "--input-type=module", "-")
	cmd.Dir = dir
	cmd.Stdin = strings.NewReader(script)
	cmd.Env = []string{"NODE_OPTIONS="}
	raw, err := cmd.Output()
	must(t, err)
	var tags []string
	must(t, json.Unmarshal(raw, &tags))
	if len(tags) != len(input) {
		t.Fatal("missing scope")
	}
	for i, tag := range tags {
		if !scope.Matches("turn", traceA, tag) || scope.Matches("turn", traceB, tag) {
			t.Fatalf("wrong scope for %s", input[i])
		}
	}
}
