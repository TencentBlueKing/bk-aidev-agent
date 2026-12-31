package telemetry

import (
	"bytes"
	"context"
	"encoding/binary"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/net/http2"
	"golang.org/x/net/http2/h2c"
)

func TestGRPCTransportSelection(t *testing.T) {
	cleanTargets(t)
	for _, endpoint := range []string{"collector:4317", "grpcs://collector:4317", "https://collector:4317/"} {
		target, ok := validateTarget(endpoint, "test", "grpc")
		if !ok || !strings.HasPrefix(target.endpoint, "https://") {
			t.Fatal("TLS downgraded")
		}
	}
	for _, endpoint := range []string{"grpc://one:80:90", "grpc://::1:3", "grpc://localhost/path", "grpc://user@host", "http://host?", "grpc://host#", "grpc://host:0", "grpc://[fe80::1]", "http://0.0.0.0", "grpc://224.0.0.1", "grpc://host/%2f", "grpc://host:65536", "grpc://host:", "http://169.254.169.254"} {
		if _, ok := validateTarget(endpoint, "test", "grpc"); ok {
			t.Fatal("invalid collector", endpoint)
		}
	}
	raw := encodedTargets(`[{"url":"grpc://collector:4317","token":"one"},{"url":"http://collector:4317/","token":"one"},{"url":"https://collector:4317","token":"one"},{"url":"http://collector:4317","token":"two"}]`)
	targets := PlatformTargets(raw)
	if len(targets) != 3 || !strings.HasPrefix(targets[0].endpoint, "http://") || !targets[0].grpc {
		t.Fatal("wrong target identity")
	}
}

func TestH2CPriorKnowledgeNoProxyOrRedirect(t *testing.T) {
	var calls, leaks int32
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { atomic.AddInt32(&leaks, 1) }))
	defer other.Close()
	t.Setenv("HTTP_PROXY", other.URL)
	t.Setenv("HTTPS_PROXY", other.URL)
	srv := httptest.NewServer(h2c.NewHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		data, e := io.ReadAll(r.Body)
		if e != nil || r.Method != "POST" || r.ProtoMajor != 2 || r.URL.Path != "/opentelemetry.proto.collector.trace.v1.TraceService/Export" || r.Header.Get("X-Bk-Token") != "local" || r.Header.Get("Te") != "trailers" || r.Header.Get("Content-Type") != "application/grpc" || len(data) < 5 || data[0] != 0 || int(binary.BigEndian.Uint32(data[1:])) != len(data)-5 || !bytes.Equal(data[5:], encode(fixture())) {
			t.Error("invalid gRPC envelope")
		}
		http.Redirect(w, r, other.URL, http.StatusTemporaryRedirect)
	}), &http2.Server{}))
	defer srv.Close()
	target, ok := validateTarget("grpc"+strings.TrimPrefix(srv.URL, "http"), "local", "grpc")
	if !ok {
		t.Fatal("missing h2c")
	}
	ex := target.start("", nil)
	if ex.send(context.Background(), fixture()) {
		t.Fatal("accepted redirect")
	}
	ex.Close()
	if atomic.LoadInt32(&calls) != 1 || atomic.LoadInt32(&leaks) != 0 {
		t.Fatal("redirect, replay or proxy")
	}
}

func TestH2CResponseValidation(t *testing.T) {
	for _, row := range []struct {
		name, content, status string
		body                  []byte
		ok                    bool
	}{
		{"empty", "application/grpc", "0", []byte{0, 0, 0, 0, 0}, true},
		{"warning", "application/grpc+proto", "0", []byte{0, 0, 0, 0, 5, 10, 3, 18, 1, 'w'}, true},
		{"rejected", "application/grpc", "0", []byte{0, 0, 0, 0, 4, 10, 2, 8, 1}, false},
		{"missing", "application/grpc", "", []byte{0, 0, 0, 0, 0}, false},
		{"error", "application/grpc", "7", []byte{0, 0, 0, 0, 0}, false},
		{"bad-type", "text/plain", "0", []byte{0, 0, 0, 0, 0}, false},
		{"bad-length", "application/grpc", "0", []byte{0, 0, 0, 0, 1}, false},
		{"compressed", "application/grpc", "0", []byte{1, 0, 0, 0, 0}, false},
	} {
		t.Run(row.name, func(t *testing.T) {
			srv := httptest.NewServer(h2c.NewHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				io.Copy(io.Discard, r.Body)
				w.Header().Set("Content-Type", row.content)
				w.Header().Set("Trailer", "Grpc-Status")
				w.Write(row.body)
				if row.status != "" {
					w.Header().Set("Grpc-Status", row.status)
				}
			}), &http2.Server{}))
			defer srv.Close()
			target, _ := validateTarget(srv.URL, "local", "grpc")
			ex := target.start("", nil)
			defer ex.Close()
			if ex.send(context.Background(), fixture()) != row.ok {
				t.Fatal("incorrect acceptance")
			}
		})
	}
}

func TestGRPCSecureTargetNeverSendsPlaintext(t *testing.T) {
	listener, e := net.Listen("tcp4", "127.0.0.1:0")
	if e != nil {
		t.Fatal(e)
	}
	defer listener.Close()
	result := make(chan bool, 1)
	go func() {
		c, e := listener.Accept()
		if e != nil {
			result <- false
			return
		}
		defer c.Close()
		c.SetReadDeadline(time.Now().Add(2 * time.Second))
		b := make([]byte, 4096)
		n, _ := c.Read(b)
		result <- n > 0 && b[0] == 22 && !bytes.Contains(b[:n], []byte("local-secret"))
	}()
	target, _ := validateTarget(listener.Addr().String(), "local-secret", "grpc")
	ex := target.start("", nil)
	defer ex.Close()
	if ex.send(context.Background(), fixture()) {
		t.Fatal("TLS unexpectedly accepted")
	}
	select {
	case ok := <-result:
		if !ok {
			t.Fatal("sent cleartext")
		}
	case <-time.After(3 * time.Second):
		t.Fatal("missing client hello")
	}
}
