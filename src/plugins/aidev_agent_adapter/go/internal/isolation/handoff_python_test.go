//go:build handoffinterop

package isolation

import (
	"net"
	"net/http"
	"os"
	"strconv"
	"testing"
	"time"

	"aidev/adapter/internal/telemetry"
)

// Executed only by the Python transfer test, after replacing the interpreter.
func TestPythonHandoff(t *testing.T) {
	h, err := ReceiveHandoff(os.Getenv("SANDBOX_ID"))
	if err != nil || h == nil {
		t.Fatal("no handoff")
	}
	defer h.Close()
	if h.Stop == nil || strconv.Itoa(h.PID) != os.Getenv("TEST_CHILD") || h.Engine != "hermes" {
		t.Fatal("child identity")
	}
	for name, ln := range map[string]net.Listener{"MODEL": h.Model, "TRACE": h.Trace} {
		if ln == nil || ln.Addr().String() != "127.0.0.1:"+os.Getenv("TEST_"+name) {
			t.Fatal("wrong listener", name)
		}
		conn, err := net.DialTimeout("tcp4", ln.Addr().String(), time.Second)
		if err != nil {
			t.Fatal("dial", name)
		}
		conn.Close()
		if err := ln.(*net.TCPListener).SetDeadline(time.Now().Add(time.Second)); err != nil {
			t.Fatal(err)
		}
		peer, err := ln.Accept()
		if err != nil {
			t.Fatal("accept", name)
		}
		peer.Close()
		if err := ln.(*net.TCPListener).SetDeadline(time.Time{}); err != nil {
			t.Fatal(err)
		}
	}
	receiver := telemetry.ResumeEngine(h.Trace, h.TraceToken, true)
	h.Trace = nil
	defer receiver.Close()
	addr, auth := receiver.Settings()
	if addr != "http://127.0.0.1:"+os.Getenv("TEST_TRACE") || auth != "Bearer "+h.TraceToken {
		t.Fatal("trace identity")
	}
	client := http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}}
	for key, status := range map[string]int{auth: 200, "Bearer wrong": 401} {
		req, err := http.NewRequest("POST", addr+"/v1/traces", nil)
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Authorization", key)
		res, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		res.Body.Close()
		if res.StatusCode != status {
			t.Fatal("trace authorization", res.StatusCode)
		}
	}
	h.Close()
	if h.TraceToken != "" || h.Environment != nil || h.Model != nil || h.Stop != nil {
		t.Fatal("handoff retained credentials or resources")
	}
}
