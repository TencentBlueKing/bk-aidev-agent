package platform_test

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"aidev/adapter/internal/acp"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
)

func TestMountedTurnRestoresAfterReopen(t *testing.T) {
	for _, engine := range []string{"opencode", "pi", "hermes"} {
		t.Run(engine, func(t *testing.T) {
			t.Setenv("AIDEV_ENGINE_UID", "")
			c, s, _ := platform.MountedEngine(t, engine)
			c.Command = []string{os.Args[0], "mounted-peer"}
			c.Timeout = 5
			for _, run := range []string{"first", "resume"} {
				j, e := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
				if e != nil {
					t.Fatal(e)
				}
				var out bytes.Buffer
				err := acp.Chat(context.Background(), c, s, j, run, "thread", "hello", 0, &out)
				remote, e := j.RemoteSession("thread")
				j.Close()
				if err != nil || e != nil || remote == "" || !strings.Contains(out.String(), "RUN_FINISHED") {
					t.Fatalf("%s failed: %v %v", run, err, e)
				}
			}
		})
	}
}
