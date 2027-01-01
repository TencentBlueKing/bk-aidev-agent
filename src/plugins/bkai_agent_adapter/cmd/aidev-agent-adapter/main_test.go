package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"aidev/adapter/internal/entry"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/protocol"
)

func fixture(t *testing.T) (config, string) {
	t.Helper()
	t.Setenv("AIDEV_ACCESS_TOKEN", "test-only")
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	c := config{Endpoint: "https://example.org/", Tenant: "租户", Agent: "a", App: "app", Subject: "😀", Version: "draft", Engine: "pi", Root: root}
	data, err := json.Marshal(c)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(root, "private-config.json")
	if err = os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
	return c, path
}

func TestIdentity(t *testing.T) {
	c, _ := fixture(t)
	// Generated using the original Settings.identity JSON representation.
	const want = "fb03393e3f4fe292b3bb557eff3393f8494566251630cfc4483bbefb631b52dd"
	if c.Identity() != want {
		t.Fatal("identity incompatible")
	}
	c.Version = "v2"
	if c.Identity() != want {
		t.Fatal("version changed identity")
	}
	c.Subject = ""
	if c.Identity() == want {
		t.Fatal("subject ignored")
	}
}

func TestReplayCLI(t *testing.T) {
	c, path := fixture(t)
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		t.Fatal(err)
	}
	if _, err = j.Claim("r", "t", "fp"); err != nil {
		t.Fatal(err)
	}
	events := make([]protocol.Event, 260)
	for i := range events {
		events[i] = protocol.Event{"type": "CUSTOM", "value": json.Number("9007199254740993")}
	}
	events = append(events, protocol.Event{"type": "RUN_FINISHED"})
	if err = j.Append("r", events, true); err != nil {
		t.Fatal(err)
	}
	if err = j.Close(); err != nil {
		t.Fatal(err)
	}
	args := []string{"--config", path, "replay", "--run-id", "r", "--after"}
	var out, stderr bytes.Buffer
	if execute(append(args, "2"), &out, &stderr) != 0 || stderr.Len() != 0 {
		t.Fatal("replay failed")
	}
	dec := json.NewDecoder(&out)
	dec.UseNumber()
	for i := 3; i <= 262; i++ {
		var e journal.Envelope
		if err = dec.Decode(&e); err != nil {
			t.Fatal(err)
		}
		if e.Sequence != int64(i) || e.ID != fmt.Sprintf("r:%d", i) || e.Thread != "t" {
			t.Fatal(i, e)
		}
		if i < 262 && e.Event["value"] != json.Number("9007199254740993") {
			t.Fatal("lost precision")
		}
	}
	if dec.Decode(new(journal.Envelope)) != io.EOF {
		t.Fatal("extra events")
	}
	out.Reset()
	if execute(append(args, "262"), &out, &stderr) != 0 || out.Len() != 0 {
		t.Fatal("end cursor")
	}
	for _, cursor := range []string{"263", "-1"} {
		stderr.Reset()
		if execute(append(args, cursor), &out, &stderr) != 1 || out.Len() != 0 || strings.Contains(stderr.String(), path) || strings.Contains(stderr.String(), "test-only") {
			t.Fatal("unsafe failure")
		}
	}
}

func TestInvalidArgumentsDoNotOpenJournal(t *testing.T) {
	c, path := fixture(t)
	for _, args := range [][]string{{"replay"}, {"--config", path, "replay"}, {"--config", path, "replay", "--run-id", "r", "--after", "bad"}} {
		if execute(args, io.Discard, io.Discard) != 2 {
			t.Fatal("usage error expected")
		}
	}
	if _, err := os.Stat(filepath.Join(c.Root, "journal")); !os.IsNotExist(err) {
		t.Fatal("journal created")
	}
}

func TestPollDefaultAndExplicitZero(t *testing.T) {
	_, path := fixture(t)
	c, err := load(path)
	if err != nil || c.Poll != 60 {
		t.Fatal("missing default interval")
	}
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	b = append(b[:len(b)-1], []byte(`,"poll_seconds":0}`)...)
	if err = os.WriteFile(path, b, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = load(path); err == nil {
		t.Fatal("accepted zero interval")
	}
}

func TestSinglePromptEventOutput(t *testing.T) {
	var out bytes.Buffer
	w := entry.EventWriter{Out: &out}
	raw := []byte(`{"runId":"r","sequence":1,"event":{"type":"RUN_ERROR","code":"test"}}`)
	n, err := w.Write(raw)
	if err != nil || n != len(raw) || !w.Failed || strings.Contains(out.String(), "runId") || !strings.Contains(out.String(), "RUN_ERROR") {
		t.Fatal("expected bare event and failed status")
	}
}
func TestServeOptions(t *testing.T) {
	for _, args := range [][]string{{"serve"}, {"serve", "bad"}, {"serve", "--runner", "extra"}} {
		if execute(args, io.Discard, io.Discard) != 2 {
			t.Fatal("invalid serve arguments")
		}
	}
	c, path := fixture(t)
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("AIDEV_ADAPTER_CONFIG", string(data))
	loaded, err := load("")
	if err != nil || loaded.Identity() != c.Identity() {
		t.Fatal("environment profile")
	}
}
