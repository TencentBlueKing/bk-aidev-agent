package openclaw

import (
	"context"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestOccupiedPortIsNotUsed(t *testing.T) {
	var calls int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { atomic.AddInt32(&calls, 1) }))
	defer server.Close()
	_, port, err := net.SplitHostPort(server.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	_, _, err = start(context.Background(), filepath.Join(dir, "unused"), port, nil, dir, "fixture", true, false)
	if err == nil || !strings.Contains(err.Error(), "port unavailable") || atomic.LoadInt32(&calls) != 0 {
		t.Fatal("attached to existing server")
	}
}
func TestReadyNoRedirect(t *testing.T) {
	var count int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/readyz" {
			t.Error("followed redirect")
		}
		if atomic.AddInt32(&count, 1) == 1 {
			http.Redirect(w, r, "/private", 302)
			return
		}
		w.WriteHeader(200)
	}))
	defer server.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	done := make(chan struct{})
	if ready(ctx, server.Listener.Addr().String(), done) != nil || atomic.LoadInt32(&count) != 2 {
		t.Fatal("incorrect readiness")
	}
	close(done)
	if ready(ctx, server.Listener.Addr().String(), done) == nil || atomic.LoadInt32(&count) != 2 {
		t.Fatal("ignored exited process")
	}
}

func TestExitedProcessCannotReconnect(t *testing.T) {
	var hits int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { atomic.AddInt32(&hits, 1) }))
	defer server.Close()
	done := make(chan struct{})
	close(done)
	stops := 0
	p := Process{address: server.Listener.Addr().String(), token: "fixture", done: done, stop: func() { stops++ }}
	if _, err := p.Connect(context.Background()); err == nil || atomic.LoadInt32(&hits) != 0 {
		t.Fatal("connected to replacement listener")
	}
	p.Close()
	p.Close()
	if stops != 1 {
		t.Fatal("duplicate release")
	}
}
