package platform

import (
	"bufio"
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

// Keep the configured origin intact until the test transport dials the fixture.
type fixtureDial struct {
	http.RoundTripper
	host string
}

func (f fixtureDial) RoundTrip(r *http.Request) (*http.Response, error) {
	req := r.Clone(r.Context())
	req.URL.Host = f.host
	return f.RoundTripper.RoundTrip(req)
}
func TestSSEEndpointContainment(t *testing.T) {
	for _, bad := range []string{"https://other.example/docs/messages", "//other.example/docs/messages", "/another", "/docs2/messages", "/docs/../admin", "/docs/%2e%2e/admin", "/docs/%252e%252e/admin", "/docs/a%5cb", "http://example.org/docs/message"} {
		if _, err := messageURL("https://example.org/docs/sse", bad); err == nil {
			t.Fatal("escaped service path")
		}
	}
	for _, bad := range []string{"/", "/admin", "/messagesX", "/sse-other"} {
		if _, err := messageURL("https://example.org/sse", bad); err == nil {
			t.Fatal("root path too permissive")
		}
	}
	for _, valid := range []string{"messages?session=x", "/message", "/sse/post"} {
		if _, err := messageURL("https://example.org/sse", valid); err != nil {
			t.Fatal("rejected valid endpoint")
		}
	}
}
func TestSSEEndpointLifetime(t *testing.T) {
	cl := remoteFixture(t)
	cl.c.AuthOrigins = []string{"https://192.0.2.1"}
	s, e := cl.Sync(context.Background())
	must(t, e)
	release := make(chan struct{})
	up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, "event: endpoint\r\ndata: /docs/messages?session=private\r\n\r\n")
			w.(http.Flusher).Flush()
			select {
			case <-release:
			case <-r.Context().Done():
			case <-time.After(5 * time.Second):
			}
			return
		}
		if r.URL.Query().Get("session") != "private" || r.Header.Get("X-Bkapi-Authorization") == "" {
			t.Error("lost endpoint")
		}
		w.WriteHeader(202)
	}))
	t.Cleanup(up.Close)
	d := s.route.mcp["docs"]
	d.legacy = true
	d.target = "https://192.0.2.1/docs/sse"
	s.route.mcp["docs"] = d
	u, e := url.Parse(up.URL)
	must(t, e)
	s.route.transport = fixtureDial{up.Client().Transport, u.Host}
	p, at := serveTools(t, s, "docs")
	p.Bind("session")
	resp, e := (&http.Client{Timeout: 4 * time.Second}).Get(at)
	must(t, e)
	defer resp.Body.Close()
	scan := bufio.NewScanner(resp.Body)
	if !scan.Scan() || !scan.Scan() || !strings.HasPrefix(scan.Text(), "data: /messages/") || strings.Contains(scan.Text(), "private") {
		t.Fatal("endpoint not rewritten")
	}
	local := "http://" + p.host + strings.TrimPrefix(scan.Text(), "data: ")
	sendRPC(t, local, "", "", 405)
	sendRPC(t, local, "", strings.Replace(rpcCall, "read", "write", 1), 403)
	sendRPC(t, local, "", rpcCall, 202)
	close(release)
	for scan.Scan() {
	}
	must(t, scan.Err())
	sendRPC(t, local, "", rpcCall, 403)
}
