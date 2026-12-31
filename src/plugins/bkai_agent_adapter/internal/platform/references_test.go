package platform

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/protocol"
)

const preview = "https://portal/agent-develop/knowledgebase?doc=1"

func TestReferenceLinks(t *testing.T) {
	for _, bad := range []string{"//other/path", "javascript:bad", "file:///tmp/doc", "https://user@example.org", "http://", "https://[", "/a\\b", "plain", "/a\nb"} {
		if citationURL(bad) != "" {
			t.Error("unsafe link")
		}
	}
	if citationURL("https://portal//agent-develop/knowledgebase?doc=1") != preview {
		t.Fatal("preview not normalized")
	}
	if citationURL("/docs/a?q=1") != "/docs/a?q=1" {
		t.Fatal("relative path lost")
	}
}
func TestCitationIdentityAndOrder(t *testing.T) {
	s := referenceScope{numbers: map[string]int{}}
	src := object{"path": "https://example.org/a", "display_name": "Guide", "preview_path": preview}
	other := object{"path": "https://example.org/b", "title": "Second", "preview_path": preview}
	passages := []any{"来源链接：" + preview, "来源链接：https://example.org/b", "title\n来源链接：https://example.org/a\ntext", "来源链接：https://untrusted"}
	v := object{"passages": passages, "sources": []object{src, src, other, {"path": "javascript:bad"}}}
	display, raw := s.annotate(v)
	if len(display) != 2 || raw[0]["citation_index"] != 2 || display[1]["name"] != "[1] Second" || display[0]["url"] != preview || raw[0]["url"] != src["path"] || display[0]["originFile"] != src["path"] {
		t.Fatal("wrong order or projection")
	}
	if passages[0] != "来源链接："+preview || passages[3] != "来源链接：https://untrusted" || !strings.HasPrefix(passages[2].(string), "引用编号：[2]") || v["citation_instruction"] == nil {
		t.Fatal("ambiguous source assigned")
	}
	v = object{"passages": []any{"来源链接：" + preview}, "sources": []object{src}}
	display, _ = s.annotate(v)
	if display[0]["citation_index"] != 2 || v["citation_instruction"] == nil {
		t.Fatal("number changed across searches")
	}
	v = object{"passages": []any{"来源链接：" + preview}, "sources": []object{{"path": preview, "file_name": "Uploaded"}}}
	display, _ = s.annotate(v)
	if display[0]["name"] != "[3] Uploaded" || display[0]["originFile"] != "" {
		t.Fatal("preview only")
	}
	v = object{"passages": []any{}, "sources": []object{src}}
	display, _ = s.annotate(v)
	if len(display) != 0 || v["citation_instruction"] != nil {
		t.Fatal("empty passages tagged")
	}
}
func withKnowledge() object {
	data := basic()
	data["knowledgebases"] = object{"items": []object{{"id": 1, "name": "Docs"}}}
	return data
}
func startReferences(t *testing.T, s Snapshot, emit func(protocol.Event) error) (*ModelProxy, string, string, string) {
	t.Helper()
	p, at := serveTools(t, s, builtinName)
	sid, _ := sendRPC(t, at, "", rpcInit, 200)
	_, list := sendRPC(t, at, sid, rpcList, 200)
	if !strings.Contains(list, "reference_key") || !strings.Contains(list, "关联码") {
		t.Fatal("missing required parameter")
	}
	prompt, e := p.KnowledgePrompt("question", emit)
	must(t, e)
	match := regexp.MustCompile(`reference_key="([a-f0-9]{16})"`).FindStringSubmatch(prompt)
	if len(match) != 2 || !strings.HasSuffix(prompt, "\n\nquestion") || strings.Contains(prompt, "knowledge_retrieval") {
		t.Fatal("bad knowledge instruction")
	}
	p.Bind("active")
	return p, at, sid, match[1]
}
func searchRPC(key, q string) string {
	raw, _ := json.Marshal(object{"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": object{"name": "knowledge_retrieval", "arguments": object{"query": q, "reference_key": key}}})
	return string(raw)
}

func TestKnowledgeMCPReplay(t *testing.T) {
	var calls int32
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		var args object
		if json.NewDecoder(r.Body).Decode(&args) != nil || args["reference_key"] != nil || !strings.HasSuffix(r.URL.Path, knowledgePath) {
			t.Error("leaked correlation")
		}
		if args["query"] == "fail" {
			w.WriteHeader(500)
			return
		}
		respond(w, object{"knowledge_content": []string{"来源链接：https://docs/a\ntext"}, "reference_documents": []object{{"metadata": object{"path": "https://docs/a", "title": "Guide", "preview_path": preview}}}})
	})
	dir, e := filepath.EvalSymlinks(t.TempDir())
	must(t, e)
	j, e := journal.Open(filepath.Join(dir, "db"), "test")
	must(t, e)
	defer j.Close()
	_, e = j.Claim("run", "thread", "fp")
	must(t, e)
	p, at, sid, key := startReferences(t, s, func(event protocol.Event) error { return j.Append("run", []protocol.Event{event}, false) })
	for _, wrong := range []string{"", "wrong"} {
		_, raw := sendRPC(t, at, sid, searchRPC(wrong, "question"), 200)
		if !strings.Contains(raw, `"isError":true`) {
			t.Fatal("accepted foreign scope")
		}
	}
	_, answer := sendRPC(t, at, sid, searchRPC(key, "question"), 200)
	if !strings.Contains(answer, "引用编号：[1]") || strings.Contains(answer, key) {
		t.Fatal("bad result")
	}
	sendRPC(t, at, sid, searchRPC(key, "fail"), 200)
	echo := object{"rawInput": object{"reference_key": key}, "content": []any{"echo " + key}}
	p.RedactReference(echo)
	if strings.Contains(fmt.Sprint(echo), key) {
		t.Fatal("echo leaked")
	}
	must(t, p.EndPrompt())
	sendRPC(t, at, sid, searchRPC(key, "late"), 403)
	batch, e := j.Replay("run", 1)
	must(t, e)
	if len(batch) != 5 || atomic.LoadInt32(&calls) != 2 {
		t.Fatal("wrong event count")
	}
	for i, suffix := range []string{"start", "result", "end", "start", "end"} {
		item := batch[i]
		if item.Sequence != int64(i+2) || item.Event["name"] != "knowledge_rag_"+suffix || item.Event["type"] != "CUSTOM" {
			t.Fatal("incorrect replay")
		}
	}
	meta := batch[1].Event["rawEvent"].(object)["data"].(object)
	if len(meta["message_id"].(string)) != 32 || meta["duration"] == nil || meta["data"].([]any)[0].(object)["originFile"] != preview {
		t.Fatal("raw metadata")
	}
	raw, _ := json.Marshal(batch)
	if strings.Contains(string(raw), key) {
		t.Fatal("key persisted")
	}
	tail, e := j.Replay("run", 4)
	must(t, e)
	if len(tail) != 2 {
		t.Fatal("cursor mismatch")
	}
}
func TestCloseDuringRetrieval(t *testing.T) {
	started, release := make(chan struct{}), make(chan struct{})
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		close(started)
		select {
		case <-release:
		case <-time.After(3 * time.Second):
		}
		respond(w, object{"knowledge_content": []string{"late"}})
	})
	var events []string
	p, _, sid, key := startReferences(t, s, func(e protocol.Event) error { events = append(events, e["name"].(string)); return nil })
	session := p.builtin.lookup(sid, false, false)
	done := make(chan error, 1)
	go func() {
		_, e := session.call(context.Background(), "knowledge_retrieval", object{"query": "test", "reference_key": key})
		done <- e
	}()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("request did not start")
	}
	must(t, p.EndPrompt())
	close(release)
	if <-done == nil || strings.Join(events, ",") != "knowledge_rag_start,knowledge_rag_end" {
		t.Fatal("late result emitted")
	}
}
func TestConcurrentReferenceNumbers(t *testing.T) {
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		respond(w, object{"knowledge_content": []string{"来源链接：https://docs/a"}, "reference_documents": []object{{"path": "https://docs/a"}}})
	})
	count := 0
	p, _, sid, key := startReferences(t, s, func(e protocol.Event) error { count++; return nil })
	other, _, otherSID, otherKey := startReferences(t, s, func(e protocol.Event) error { t.Error("foreign callback"); return nil })
	if key == otherKey {
		t.Fatal("shared reference scope")
	}
	if _, err := other.builtin.lookup(otherSID, false, false).call(context.Background(), "knowledge_retrieval", object{"query": "q", "reference_key": key}); err == nil {
		t.Fatal("accepted stale key")
	}
	var wg sync.WaitGroup
	session := p.builtin.lookup(sid, false, false)
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			v, e := session.call(context.Background(), "knowledge_retrieval", object{"query": "q", "reference_key": key})
			if e != nil || !strings.Contains(fmt.Sprint(v), "引用编号：[1]") {
				t.Error("inconsistent numbering")
			}
		}()
	}
	wg.Wait()
	must(t, p.EndPrompt())
	if count != 12 {
		t.Fatal("lost events")
	}
}

// Test-only bridge for the external package's ACP subprocess test.
func KnowledgeFixture(t *testing.T, handler http.HandlerFunc) (Config, Snapshot) {
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	s := runtimeSnapshot(t, data, handler)
	return s.route.config, s
}

func TestParkedProxyRotatesReferences(t *testing.T) {
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		respond(w, object{"knowledge_content": []string{"result"}})
	})
	p, at, sid, old := startReferences(t, s, func(protocol.Event) error { t.Error("old callback"); return nil })
	must(t, p.EndPrompt())
	if !p.Park() {
		t.Fatal("not idle")
	}
	sendRPC(t, at, sid, rpcList, 403)
	if p.Resume(Snapshot{}) || !p.Resume(s) || p.Resume(s) {
		t.Fatal("bad resume")
	}
	count := 0
	_, err := p.KnowledgePrompt("next", func(protocol.Event) error { count++; return nil })
	must(t, err)
	p.Bind("active")
	next := p.builtin.refs.key
	if old == next || next == "" {
		t.Fatal("key reused")
	}
	session := p.builtin.lookup(sid, false, false)
	if _, err = session.call(context.Background(), "knowledge_retrieval", object{"query": "q", "reference_key": old}); err == nil {
		t.Fatal("previous key accepted")
	}
	_, err = session.call(context.Background(), "knowledge_retrieval", object{"query": "q", "reference_key": next})
	must(t, err)
	if count != 3 {
		t.Fatal("missing events")
	}
}
func TestLateRetrievalAfterResume(t *testing.T) {
	started, release := make(chan struct{}), make(chan struct{})
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		close(started)
		select {
		case <-release:
		case <-time.After(3 * time.Second):
		}
		respond(w, object{"knowledge_content": []string{"late"}})
	})
	p, _, sid, key := startReferences(t, s, func(protocol.Event) error { return nil })
	session := p.builtin.lookup(sid, false, false)
	done := make(chan error, 1)
	go func() {
		_, e := session.call(context.Background(), "knowledge_retrieval", object{"query": "q", "reference_key": key})
		done <- e
	}()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("no retrieval")
	}
	must(t, p.EndPrompt())
	if !p.Park() || !p.Resume(s) {
		t.Fatal("scope not reset")
	}
	_, err := p.KnowledgePrompt("next", func(protocol.Event) error { t.Error("cross-turn result"); return nil })
	must(t, err)
	close(release)
	if <-done == nil || p.builtin.refs.pending != 0 {
		t.Fatal("stale response accepted")
	}
}

func TestParkRejectsOutstandingHTTP(t *testing.T) {
	data := withKnowledge()
	data["resources"] = []object{{"id": 1, "type": "knowledgebase"}}
	started, release := make(chan struct{}), make(chan struct{})
	s := runtimeSnapshot(t, data, func(w http.ResponseWriter, r *http.Request) {
		close(started)
		select {
		case <-release:
		case <-time.After(3 * time.Second):
		}
		respond(w, object{"knowledge_content": []string{"late"}})
	})
	p, at, sid, key := startReferences(t, s, func(protocol.Event) error { return nil })
	req, e := http.NewRequest("POST", at, strings.NewReader(searchRPC(key, "question")))
	must(t, e)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Mcp-Session-Id", sid)
	done := make(chan struct{})
	go func() {
		defer close(done)
		resp, e := (&http.Client{Timeout: 4 * time.Second}).Do(req)
		if e == nil {
			resp.Body.Close()
		}
	}()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("no request")
	}
	must(t, p.EndPrompt())
	if p.Park() || p.Resume(s) {
		t.Error("shared proxy with a pending handler")
	}
	close(release)
	<-done
}
