package platform

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

type idleFixture func(*http.Request) (*http.Response, error)

func (f idleFixture) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func TestIdlePerRead(t *testing.T) {
	for _, phase := range []string{"headers", "body", "downstream"} {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		req, _ := http.NewRequestWithContext(ctx, "GET", "http://example.test", nil)
		tr := idleTransport{idleFixture(func(r *http.Request) (*http.Response, error) {
			if phase == "headers" {
				<-r.Context().Done()
				return nil, r.Context().Err()
			}
			if phase == "downstream" {
				return &http.Response{Body: io.NopCloser(strings.NewReader("ok"))}, nil
			}
			reader, writer := io.Pipe()
			go func() { <-r.Context().Done(); writer.CloseWithError(r.Context().Err()) }()
			return &http.Response{Body: reader}, nil
		}), 30 * time.Millisecond}
		resp, e := tr.RoundTrip(req)
		if phase == "downstream" {
			time.Sleep(60 * time.Millisecond)
		}
		if e == nil {
			var b []byte
			b, e = io.ReadAll(resp.Body)
			resp.Body.Close()
			if phase == "downstream" && string(b) != "ok" {
				t.Error("downstream delay killed stream")
			}
		}
		cancel()
		if phase != "downstream" && !errors.Is(e, os.ErrDeadlineExceeded) {
			t.Error(phase, e)
		}
	}
	if !transportFailure(&net.DNSError{Err: "unavailable"}) {
		t.Fatal("DNS failure did not qualify")
	}
}
func TestDraftFallbackNoConflictRetry(t *testing.T) {
	var calls int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		w.WriteHeader(409)
		io.WriteString(w, `{"error":{"code":"ABORTED"}}`)
	})
	s := snapshotForProxy(t, func(http.ResponseWriter, *http.Request) { t.Error("catalog should not be reached") })
	s.route.config = cl.c
	s.route.config.Version = "draft"
	s.route.config.Generation = 1
	s.route.platformTransport = cl.http.Transport
	if s.route.resolve(context.Background(), s.route.client(0), object{}) != "" || atomic.LoadInt32(&calls) != 1 {
		t.Fatal("retried conflict")
	}
	for _, v := range []any{json.Number("1"), object{}, false} {
		if _, e := cl.modelRoute(info{Model: object{"fallback_model": v}}, "primary"); e == nil {
			t.Fatal("invalid fallback")
		}
	}
}
func TestGatewayIdleLegacyPost(t *testing.T) {
	_, s := OpenClawFixture(t)
	entered, release := make(chan struct{}), make(chan struct{})
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { close(entered); <-release; w.WriteHeader(202) }))
	defer up.Close()
	s.route.transport = up.Client().Transport
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	defer func() {
		select {
		case <-release:
		default:
			close(release)
		}
	}()
	path := "/messages/test"
	p.posts.Store(path, destination{target: up.URL})
	do := func(at, body string) int {
		req := httptest.NewRequest("POST", "http://"+p.host+at, strings.NewReader(body))
		req.Header.Set("Authorization", "Bearer "+p.key)
		w := httptest.NewRecorder()
		p.ServeHTTP(w, req)
		return w.Code
	}
	if do("/v1/chat/completions", "{}") != 400 || !p.Park() || do(path, rpcCall) != 403 {
		t.Fatal("unbound policy")
	}
	done := make(chan int, 1)
	go func() { done <- do(path, rpcList) }()
	select {
	case <-entered:
	case <-time.After(time.Second):
		t.Fatal("discovery blocked")
	}
	if !p.Resume(s) || !p.Park() {
		t.Fatal("discovery prevented reuse")
	}
	close(release)
	if <-done != 202 {
		t.Fatal("delivery")
	}
}
func TestHermesRetiredLinksAndCache(t *testing.T) {
	c, s := HermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	for _, rel := range []string{"skills/retired", "plugins/aidev-runtime", "SOUL.md"} {
		path := filepath.Join(home, rel)
		must(t, os.MkdirAll(filepath.Dir(path), 0700))
		must(t, os.Symlink(filepath.Join(c.Root, ".hermes-123", "profile", rel), path))
	}
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	for _, rel := range []string{"skills/retired", "plugins/aidev-runtime", "SOUL.md"} {
		if target, _ := os.Readlink(filepath.Join(home, rel)); strings.Contains(target, ".hermes-123") {
			t.Fatal("stale link", rel)
		}
	}
}
func TestHermesRejectBeforeSeed(t *testing.T) {
	c, s := HermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	must(t, os.MkdirAll(home, 0700))
	must(t, os.WriteFile(filepath.Join(home, legacyLedger), []byte("invalid"), 0600))
	if _, p, e := s.StartProxy(context.Background()); e == nil {
		p.Close()
		t.Fatal("accepted invalid ledger")
	}
	if _, e := os.Lstat(filepath.Join(home, "models_dev_cache.json")); !os.IsNotExist(e) {
		t.Fatal("seeded rejected home")
	}
}
func TestMCPReadLimit(t *testing.T) {
	for _, n := range []int{16 << 20, 16<<20 + 1} {
		r := httptest.NewRequest("POST", "/", strings.NewReader(strings.Repeat(" ", n-2)+"{}"))
		if _, e := readMCP(r); (e == nil) != (n == 16<<20) {
			t.Fatal(n, e)
		}
	}
}

func TestToolOriginIsolation(t *testing.T) {
	p := &ModelProxy{route: &modelRoute{mcp: map[string]destination{"docs": {legacy: true, allowed: map[string]bool{"read": true}}, "a": {}, "a_b": {}}}}
	for _, name := range []string{"docs/read", "docs__read", "docs_read"} {
		meta, ok := p.ToolOrigin("hermes", name)
		if !ok || meta.Server != "docs" || meta.Transport != "sse" {
			t.Fatal(name)
		}
	}
	for _, name := range []string{"docs/write", "docs__write", "a_b_read", "unknown/read"} {
		if _, ok := p.ToolOrigin("openclaw", name); ok {
			t.Fatal("misattributed", name)
		}
	}
}

func TestHermesAffinityBacklog(t *testing.T) {
	a := hermesAffinity{session: "current", started: 10000}
	key := "gwk_" + strings.Repeat("1", 24)
	payload, e := json.Marshal([]any{"affinity", "current", key, 10001})
	must(t, e)
	n := 0
	if !a.receiveAll(func(buf []byte) (int, error) {
		n++
		switch n {
		case 65:
			return 0, syscall.EINTR
		case 100:
			return copy(buf, payload), nil
		case 101:
			return 0, syscall.EAGAIN
		}
		return copy(buf, "[]"), nil
	}) || a.key != key || n != 101 {
		t.Fatal("backlog lost")
	}
	if a.receiveAll(func([]byte) (int, error) { return 0, syscall.EIO }) || a.receiveAll(func([]byte) (int, error) { return 0, nil }) {
		t.Fatal("unconfirmed drain")
	}
}

func TestHermesOptionalLinks(t *testing.T) {
	c, s := HermesFixture(t)
	home := filepath.Join(c.Root, "hermes-runtime")
	for _, dir := range []string{"skills", "plugins"} {
		must(t, os.MkdirAll(filepath.Join(home, dir), 0700))
		must(t, os.Symlink("../user", filepath.Join(home, dir, "mine")))
	}
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	p.Close()
	for _, dir := range []string{"skills", "plugins"} {
		if target, e := os.Readlink(filepath.Join(home, dir, "mine")); e != nil || target != "../user" {
			t.Fatal("changed user link")
		}
	}
	must(t, os.Symlink("../user", filepath.Join(home, "plugins", "aidev-runtime")))
	if _, p, e = s.StartProxy(context.Background()); e == nil {
		p.Close()
		t.Fatal("accepted required conflict")
	}
}

func TestHermesRemovedPromptAndPlugin(t *testing.T) {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		data["prompt"] = object{"content": ""}
		respond(w, data)
	})
	cl.c.Engine = "hermes"
	cl.c.Version = "v1"
	s, e := cl.Sync(context.Background())
	must(t, e)
	home := filepath.Join(cl.c.Root, "hermes-runtime")
	for _, rel := range []string{"SOUL.md", "plugins/aidev-runtime"} {
		dest := filepath.Join(home, rel)
		must(t, os.MkdirAll(filepath.Dir(dest), 0700))
		must(t, os.Symlink(filepath.Join(cl.c.Root, ".hermes-42", "profile", rel), dest))
	}
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	for _, rel := range []string{"SOUL.md", "plugins/aidev-runtime"} {
		if _, e := os.Lstat(filepath.Join(home, rel)); !os.IsNotExist(e) {
			t.Fatal("revoked link still present", rel)
		}
	}
}
