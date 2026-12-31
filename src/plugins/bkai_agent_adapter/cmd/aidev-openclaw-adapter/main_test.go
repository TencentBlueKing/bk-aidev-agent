package main

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestOpenClawOptions(t *testing.T) {
	for _, args := range [][]string{nil, {"--config"}, {"--runner", "extra"}, {"--invalid"}, {"serve"}, {"--config", "x", "--runner", "bad"}} {
		if execute(args, io.Discard, io.Discard) != 2 {
			t.Error("invalid syntax accepted")
		}
	}
}
func TestOpenClawRejectsOtherEngine(t *testing.T) {
	t.Setenv("AIDEV_ACCESS_TOKEN", "test-only")
	profile := fmt.Sprintf(`{"engine":"pi","root":%q,"tenant_id":"tenant","endpoint":"https://example.invalid","agent_app_code":"app","agent_code":"agent","version":"draft"}`, t.TempDir())
	t.Setenv("AIDEV_ADAPTER_CONFIG", profile)
	path := filepath.Join(t.TempDir(), "private-profile")
	if err := os.WriteFile(path, []byte(profile), 0600); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{{"--runner"}, {"--config", path}, {"--config", path, "--runner"}} {
		var out, stderr bytes.Buffer
		if execute(args, &out, &stderr) != 1 || out.Len() != 0 || strings.Contains(stderr.String(), path) || strings.Contains(stderr.String(), "test-only") {
			t.Error("unsafe launcher failure")
		}
	}
}
