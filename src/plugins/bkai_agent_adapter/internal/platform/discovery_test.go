package platform

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
)

func TestDiscoveryOutageRestrictsCatalog(t *testing.T) {
	for _, status := range []int{0, 502, 503, 504} {
		t.Run(fmt.Sprint(status), func(t *testing.T) {
			var offline int32
			s := runtimeSnapshot(t, withKnowledge(), func(w http.ResponseWriter, r *http.Request) {
				if strings.HasSuffix(r.URL.Path, knowledgePath) {
					respond(w, object{"knowledge_content": []string{"answer"}})
					return
				}
				if !strings.HasSuffix(r.URL.Path, discoveryPath) {
					t.Error("unexpected invoke")
					return
				}
				if atomic.LoadInt32(&offline) == 0 {
					respond(w, object{"tools": []object{testTool("lookup", "v1")}})
					return
				}
				if status == 0 {
					panic(http.ErrAbortHandler)
				}
				http.Error(w, "unavailable", status)
			})
			ctx := context.Background()
			session := &toolSession{route: s.route}
			list, e := session.discover(ctx)
			must(t, e)
			if len(list) != 2 {
				t.Fatal("missing initial tools")
			}
			atomic.StoreInt32(&offline, 1)
			list, e = session.discover(ctx)
			must(t, e)
			if len(list) != 1 || list[0]["name"] != "knowledge_retrieval" || session.catalog != nil {
				t.Fatal("failed discovery retained tools")
			}
			if _, e = session.call(ctx, "lookup", object{"id": 1}); e == nil {
				t.Fatal("stale invocation")
			}
			v, e := session.call(ctx, "knowledge_retrieval", object{"query": "q"})
			must(t, e)
			if v.(object)["matched"] != true {
				t.Fatal("missing knowledge")
			}
			atomic.StoreInt32(&offline, 0)
			if _, e = session.call(ctx, "lookup", object{"id": 1}); e == nil {
				t.Fatal("restored without rediscovery")
			}
			list, e = session.discover(ctx)
			must(t, e)
			if len(list) != 2 {
				t.Fatal("did not recover")
			}
		})
	}
}
func TestDiscoveryRejectionDoesNotFallback(t *testing.T) {
	for _, tc := range []struct {
		status int
		code   string
	}{{403, "NO_PERMISSION"}, {200, "ABORTED"}, {503, "IAM_NO_PERMISSION"}, {502, "UNAUTHENTICATED"}, {504, "RATELIMIT_EXCEED"}, {500, "INTERNAL"}} {
		s := runtimeSnapshot(t, withKnowledge(), func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(tc.status)
			json.NewEncoder(w).Encode(object{"result": false, "error": object{"code": tc.code}})
		})
		session := &toolSession{route: s.route}
		if _, e := session.discover(context.Background()); e == nil || session.catalog != nil {
			t.Fatalf("masked rejection %d", tc.status)
		}
	}
}
func TestDiscoveryNeedsValidBindings(t *testing.T) {
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) { http.Error(w, "unavailable", 503) })
	if _, e := (&toolSession{route: s.route}).discover(context.Background()); e == nil {
		t.Fatal("missing knowledge treated as success")
	}
	s = runtimeSnapshot(t, withKnowledge(), func(w http.ResponseWriter, r *http.Request) {
		respond(w, object{"tools": []object{testTool("invalid", "")}})
	})
	if _, e := (&toolSession{route: s.route}).discover(context.Background()); e == nil {
		t.Fatal("ignored malformed catalog")
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, e := (&toolSession{route: s.route}).discover(ctx); e == nil {
		t.Fatal("cancelled discovery succeeded")
	}
}
func TestToolOnlyPromptPreserved(t *testing.T) {
	s := runtimeSnapshot(t, basic(), nil)
	p, _ := serveTools(t, s, builtinName)
	text, e := p.KnowledgePrompt("test", nil)
	must(t, e)
	if text != "test" {
		t.Fatal("injected unbound knowledge")
	}
}
