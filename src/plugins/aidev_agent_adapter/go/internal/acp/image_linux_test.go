//go:build engineimage

package acp

import (
	"bytes"
	"context"
	"encoding/json"
	"encoding/pem"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"
	"time"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/telemetry"
)

// Run one test per matching offline image. A disposable test CA authenticates
// the loopback platform. Neither the checkout nor host credentials are mounted.
func TestEngineImage(t *testing.T) {
	engine := os.Getenv("TEST_ENGINE")
	if engine != "pi" && engine != "openclaw" && engine != "hermes" && engine != "opencode" {
		t.Fatal("select a runtime image")
	}
	if engine == "hermes" {
		for _, mode := range []string{"1", "0"} {
			t.Run("managed-"+mode, func(t *testing.T) { t.Setenv("AIDEV_HERMES_MANAGED_GATEWAY", mode); exerciseImage(t, engine) })
		}
		return
	}
	exerciseImage(t, engine)
}
func exerciseImage(t *testing.T, engine string) {
	root := t.TempDir()
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		json.NewEncoder(w).Encode(object{"result": true, "data": object{"code": "test", "app_code": "app", "allowed_access": true, "prompt": object{"content": "hello"}}})
	}))
	defer server.Close()
	cert := filepath.Join(root, "ca.pem")
	if err := os.WriteFile(cert, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw}), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("SSL_CERT_FILE", cert)
	t.Setenv("AIDEV_ENGINE_UID", "")
	c := platform.Config{Root: root, Endpoint: server.URL, Agent: "test", App: "app", Engine: engine, Source: "agent_info", Version: "v1", Tenant: "test", Timeout: 30, EngineEnv: map[string]string{"PATH": os.Getenv("PATH")}}
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	cl := platform.New(c, "local", "")
	defer cl.Close()
	snapshot, err := cl.Sync(ctx)
	if err != nil {
		t.Fatal("sync", err)
	}
	metrics := make(chan struct{}, 1)
	if engine == "openclaw" {
		collector := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			b, e := io.ReadAll(r.Body)
			if e != nil || r.URL.Path != "/v1/metrics" || r.Header.Get("Authorization") != "" || !bytes.Contains(b, []byte("openclaw.")) {
				t.Error("invalid native metric export")
				return
			}
			select {
			case metrics <- struct{}{}:
			default:
			}
		}))
		defer collector.Close()
		t.Setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", collector.URL+"/v1/metrics")
		t.Setenv("OTEL_EXPORTER_OTLP_METRICS_HEADERS", "x-test=metric")
		c.EngineEnv["OTEL_METRIC_EXPORT_INTERVAL"] = "1000"
		receiver, e := telemetry.ListenEngine(true)
		if e != nil {
			t.Fatal(e)
		}
		defer receiver.Close()
		snapshot.BindReceiver(receiver)
	}
	live, p, err := snapshot.StartProxy(ctx)
	if err != nil {
		t.Fatal("proxy", err)
	}
	if p != nil {
		defer p.Close()
	}
	work, err := c.Workspace(snapshot)
	if err != nil {
		t.Fatal(err)
	}
	cmd, err := engineCommand(c, live, work)
	if err != nil {
		t.Fatal(err)
	}
	if engine == "openclaw" {
		validate := exec.CommandContext(ctx, "openclaw", "config", "validate", "--json")
		validate.Dir, validate.Env = cmd.Dir, cmd.Env
		out, e := validate.Output()
		var result struct {
			Valid  bool
			Issues []struct{ Path string }
		}
		if json.Unmarshal(out, &result) != nil || e != nil || !result.Valid {
			t.Fatalf("profile rejected: %v %v", e, result.Issues)
		}
		t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
		t.Setenv("AIDEV_OPENCLAW_SKIP_SESSION_CREATE", "0")
		conn, stop, e := start(ctx, nil, c, live, work)
		if e != nil {
			t.Fatal("gateway startup", e)
		}
		defer stop()
		if conn.gateway == nil {
			t.Fatal("missing gateway")
		}
		id, e := conn.gateway.Select(ctx, work, "")
		if e != nil || id == "" {
			t.Fatal("session creation", e)
		}
		if _, e = conn.gateway.Select(ctx, work, id); e != nil {
			t.Fatal("session resolution", e)
		}
		select {
		case <-metrics:
		case <-time.After(10 * time.Second):
			t.Fatal("missing native metrics")
		}
		return
	}
	conn, stop, err := start(ctx, nil, c, live, work)
	if err != nil {
		t.Fatal("start", err)
	}
	defer func() {
		stop()
		if engine == "hermes" {
			if _, err := os.Lstat(filepath.Join(live.Environment["HERMES_HOME"], "gateway.sock")); !os.IsNotExist(err) {
				t.Error("gateway socket still present after shutdown")
			}
		}
	}()
	if engine == "pi" {
		if p == nil {
			t.Fatal("missing Pi proxy")
		}
		if _, err = conn.piSelect(root, "", p); err != nil {
			t.Fatal("pi select", err)
		}
		state, e := conn.piCall("get_state", object{})
		if e != nil || state["sessionId"] == nil {
			t.Fatal("pi state", e)
		}
		return
	}
	init, err := conn.call("initialize", object{"protocolVersion": 1, "clientCapabilities": object{}}, nil)
	if err != nil || init["protocolVersion"] != json.Number("1") {
		t.Fatal("ACP initialization", err)
	}
	session, e := conn.call("session/new", object{"cwd": work, "mcpServers": []any{}}, nil)
	if e != nil || session["sessionId"] == nil {
		t.Fatal("ACP session", e)
	}

	if engine == "hermes" {
		st, e := os.Lstat(filepath.Join(live.Environment["HERMES_HOME"], "gateway.sock"))
		if e != nil || st.Mode()&os.ModeSocket == 0 {
			t.Fatal("missing live gateway socket")
		}
	}
}

var hermesImageBuild string

// The parent keeps the loopback platform alive while both Adapter builds
// synchronize independently. Only the real Hermes process survives exec.
func TestHermesImageExec(t *testing.T) {
	const pattern = "-test.run=^TestHermesImageExec$"
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	root := os.Getenv("TEST_HERMES_ROOT")
	if root == "" {
		root = t.TempDir()
		server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			json.NewEncoder(w).Encode(object{"result": true, "data": object{"code": "test", "app_code": "app", "allowed_access": true, "prompt": object{"content": "hello"}}})
		}))
		defer server.Close()
		cert := filepath.Join(root, "ca.pem")
		if e := os.WriteFile(cert, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw}), 0600); e != nil {
			t.Fatal(e)
		}
		cmd := exec.CommandContext(ctx, os.Args[0], pattern)
		cmd.Env = append(os.Environ(), "TEST_HERMES_ROOT="+root, "TEST_HERMES_PLATFORM="+server.URL, "SSL_CERT_FILE="+cert, "AIDEV_ENGINE_UID=", "AIDEV_HERMES_MANAGED_GATEWAY=1")
		if out, e := cmd.CombinedOutput(); e != nil {
			t.Fatalf("controller: %v %s", e, out)
		}
		return
	}
	in, e := isolation.ReceiveHandoff("box")
	if e != nil {
		t.Fatal(e)
	}
	defer in.Close()
	c := platform.Config{Root: root, Endpoint: os.Getenv("TEST_HERMES_PLATFORM"), Agent: "test", App: "app", Tenant: "test", Engine: "hermes", Source: "agent_info", Version: "v1", Timeout: 30, EngineEnv: map[string]string{"PATH": os.Getenv("PATH")}}
	cl := platform.New(c, "local", "")
	defer cl.Close()
	s, e := cl.Sync(ctx)
	if e != nil {
		t.Fatal(e)
	}
	work, e := c.Workspace(s)
	if e != nil {
		t.Fatal(e)
	}
	r := NewResident(ctx)
	defer r.Close()
	previous := os.Getenv("TEST_HERMES_PID")
	if previous == "" && hermesImageBuild != "0.2.92rc1" || previous != "" && hermesImageBuild != "0.2.92rc2" {
		t.Fatal("wrong test binary")
	}
	if previous != "" && (in == nil || !r.AdoptGateway(ctx, c, s, in)) {
		t.Fatal("gateway not adopted")
	}
	turn := Turn{Config: c, Snapshot: s, Resident: r}
	conn, _, end, e := turn.acquire(ctx, work, "")
	if e != nil {
		t.Fatal("acquire", e)
	}
	init, e := conn.call("initialize", object{"protocolVersion": 1, "clientCapabilities": object{}}, nil)
	if e != nil || init["protocolVersion"] != json.Number("1") {
		end(false)
		t.Fatal("initialize", e)
	}
	session, e := conn.call("session/new", object{"cwd": work, "mcpServers": []any{}}, nil)
	end(e == nil)
	if e != nil || session["sessionId"] == nil {
		t.Fatal("session", e)
	}
	h := r.ExportHermes(ctx)
	if h == nil {
		t.Fatal("export")
	}
	if previous != "" {
		if strconv.Itoa(h.PID) != previous || h.Model.Addr().String() != os.Getenv("TEST_HERMES_MODEL") {
			t.Fatal("cold start")
		}
		return
	}
	pair, release, e := h.Export("box")
	if e != nil {
		t.Fatal(e)
	}
	defer release()
	target := filepath.Join(filepath.Dir(os.Args[0]), "next.test")
	t.Fatal(syscall.Exec(target, []string{target, pattern}, append(os.Environ(), pair, "TEST_HERMES_PID="+strconv.Itoa(h.PID), "TEST_HERMES_MODEL="+h.Model.Addr().String())))
}
