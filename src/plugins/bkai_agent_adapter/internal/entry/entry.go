package entry

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/runner"
	"aidev/adapter/internal/telemetry"
)

type config = platform.Config

func Load(path string) (config, error) {
	var c config
	if err := isolation.Harden(); err != nil && isolation.Active() {
		return c, err
	}
	c.MaxPending = 32
	c.Poll = 60
	c.Timeout = 300
	if _, ok := os.LookupEnv("AIDEV_ACCESS_TOKEN"); !ok {
		return c, errors.New("missing token")
	}
	var data []byte
	var err error
	if path == "" {
		data = []byte(os.Getenv("AIDEV_ADAPTER_CONFIG"))
	} else {
		data, err = os.ReadFile(path)
		if err != nil {
			return c, err
		}
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var fields map[string]json.RawMessage
	if json.Unmarshal(data, &fields) != nil {
		return c, errors.New("invalid configuration")
	}
	if err = decoder.Decode(&c); err != nil {
		return c, err
	}
	if _, present := fields["config_source"]; !present {
		c.Source = "agent_info"
	}
	for _, v := range []string{c.Tenant, c.Agent, c.App, c.Version, c.Root, c.Endpoint} {
		if strings.TrimSpace(v) == "" || strings.ContainsAny(v, "\r\n\x00") {
			return c, errors.New("invalid configuration")
		}
	}
	switch c.Engine {
	case "openclaw", "hermes", "opencode", "pi":
	default:
		return c, errors.New("unknown engine")
	}
	if c.MaxPending < 1 || c.Timeout <= 0 || c.Timeout > float64((1<<63-1)/int64(time.Second)) || c.Command != nil && len(c.Command) == 0 || c.Poll < 1 || c.Poll > float64((1<<63-1)/int64(time.Second)) || c.Generation < 0 || c.Source != "agent_info" {
		return c, errors.New("invalid configuration")
	}
	return c, nil
}

func Chat(c config, run, thread string, after int64, out io.Writer) error {
	if c.Engine == "openclaw" {
		if e := validateOpenClaw(); e != nil {
			return e
		}
	}
	if !c.Runnable() {
		return errors.New("unsupported runtime")
	}
	text, err := io.ReadAll(io.LimitReader(os.Stdin, (1<<20)+1))
	if _, single := out.(*EventWriter); err != nil || len(text) == 0 || len(text) > 1<<20 || single && strings.TrimSpace(string(text)) == "" {
		return errors.New("invalid prompt")
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	client := platform.New(c, os.Getenv("AIDEV_ACCESS_TOKEN"), os.Getenv("AIDEV_APP_SECRET"))
	defer client.Close()
	snapshot, err := client.Sync(ctx)
	if err != nil {
		return err
	}
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		return err
	}
	defer j.Close()
	return acp.Chat(ctx, c, snapshot, j, run, thread, string(text), after, out)
}

type EventWriter struct {
	Out    io.Writer
	Failed bool
}

func (w *EventWriter) Write(p []byte) (int, error) {
	var item struct {
		Event json.RawMessage `json:"event"`
	}
	if err := json.Unmarshal(p, &item); err != nil {
		return 0, err
	}
	var e struct {
		Type string `json:"type"`
	}
	if err := json.Unmarshal(item.Event, &e); err != nil {
		return 0, err
	}
	if e.Type == "RUN_ERROR" {
		w.Failed = true
	}
	if err := json.NewEncoder(w.Out).Encode(item.Event); err != nil {
		return 0, err
	}
	return len(p), nil
}

// Take ownership before parsing the new profile. Even invalid configuration
// must retire the previous child and close inherited sockets.
func LoadAndServe(path string, resident, onlyOpenClaw bool, out io.Writer) error {
	var incoming *isolation.Handoff
	if resident {
		var err error
		incoming, err = isolation.ReceiveHandoff(os.Getenv("SANDBOX_ID"))
		if err != nil {
			return err
		}
		defer incoming.Close()
	}
	c, err := Load(path)
	if err != nil {
		return err
	}
	if onlyOpenClaw && c.Engine != "openclaw" {
		return errors.New("expected OpenClaw")
	}
	return serve(c, path, resident, out, incoming)
}
func Serve(c config, path string, resident bool, out io.Writer) error {
	return serve(c, path, resident, out, nil)
}
func serve(c config, path string, resident bool, out io.Writer, incoming *isolation.Handoff) error {
	var startup *telemetry.Startup
	if err := c.PrepareMigration(incoming); err != nil {
		return err
	}
	incoming = incoming.ForEngine(c.Engine)
	ticket := os.Getenv("CHANNEL_RUNNER_TICKET")
	if resident && ticket == "" && os.Getenv("CHANNEL_RUNNER_TICKET_FILE") != "" {
		b, err := os.ReadFile(os.Getenv("CHANNEL_RUNNER_TICKET_FILE"))
		if err != nil {
			return err
		}
		ticket = string(b)
	}

	if resident {
		startup = telemetry.BeginStartup(c.Endpoint, c.App, c.Tenant, strings.TrimSpace(ticket), c.Engine, c.Generation)
		defer func() { startup.Finish(false, nil); startup.Wait() }()
	}
	if resident && c.Engine == "openclaw" {
		if e := validateOpenClaw(); e != nil {
			return e
		}
	}
	if !resident {
		var ids [32]byte
		if _, err := rand.Read(ids[:]); err != nil {
			return err
		}
		ids[6] = ids[6]&15 | 64
		ids[8] = ids[8]&63 | 128
		ids[22] = ids[22]&15 | 64
		ids[24] = ids[24]&63 | 128
		writer := &EventWriter{Out: out}
		if err := Chat(c, hex.EncodeToString(ids[:16]), hex.EncodeToString(ids[16:]), 0, writer); err != nil {
			return err
		}
		if writer.Failed {
			return errors.New("engine failed")
		}
		return nil
	}
	if !c.Runnable() {
		return errors.New("unsupported runtime")
	}
	if strings.TrimSpace(ticket) == "" {
		return errors.New("missing runner ticket")
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	client := platform.New(c, os.Getenv("AIDEV_ACCESS_TOKEN"), os.Getenv("AIDEV_APP_SECRET"))
	defer client.Close()
	startup.Sync()
	snapshot, err := client.Sync(startup.Context(ctx))
	if err != nil {
		return err
	}
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		return err
	}
	defer j.Close()
	reload := func(ctx context.Context, next config, token string) (platform.Snapshot, http.Header, error) {
		updated := platform.New(next, token, os.Getenv("AIDEV_APP_SECRET"))
		defer updated.Close()
		snapshot, err := updated.Sync(ctx)
		return snapshot, updated.GatewayHeaders(), err
	}
	refresh := func(token string) http.Header {
		updated := platform.New(c, token, os.Getenv("AIDEV_APP_SECRET"))
		defer updated.Close()
		return updated.GatewayHeaders()
	}
	restore := func(ctx context.Context, previous config, applied platform.Snapshot, token string) (http.Header, error) {
		updated := platform.New(previous, token, os.Getenv("AIDEV_APP_SECRET"))
		defer updated.Close()
		if err := updated.Restore(ctx, applied); err != nil {
			return nil, err
		}
		return updated.GatewayHeaders(), nil
	}
	settings := runner.Settings{Incoming: incoming, Startup: startup, Refresh: refresh, Restore: restore, Reload: reload, URL: os.Getenv("CHANNEL_RUNNER_URL"), Sandbox: os.Getenv("SANDBOX_ID"), Ticket: ticket, Config: c, Snapshot: snapshot, Journal: j, Headers: client.GatewayHeaders()}
	configureUpgrade(&settings, path)
	return runner.Serve(ctx, settings)
}

func validateOpenClaw() error {
	cwd, err := os.Getwd()
	if err != nil || runtime.GOOS != "linux" || (cwd != "/opt/adapter" && cwd != "/app/workspace") {
		return errors.New("OpenClaw requires the sandbox image entrypoint")
	}
	_, err = exec.LookPath("openclaw")
	return err
}
