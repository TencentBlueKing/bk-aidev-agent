package platform_test

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/openclaw"
	"aidev/adapter/internal/platform"
)

// Run under a disposable Linux container as root. The actual gateway and
// lock-inspection subprocesses must both run without the Adapter identity.
func TestLinuxMountedGatewayIsolation(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires root in an isolated Linux container")
	}
	c, _, next := platform.MountedFixture(t)
	t.Setenv("AIDEV_ENGINE_UID", "12345")
	t.Setenv("AIDEV_ENGINE_GID", "12346")
	if err := isolation.Harden(); err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{filepath.Dir(filepath.Dir(c.Root)), filepath.Dir(c.Root)} {
		if err := isolation.Traversable(p); err != nil {
			t.Fatal(err)
		}
	}
	c, s := next(false)
	work, err := c.Workspace(s)
	if err != nil {
		t.Fatal(err)
	}
	if err = isolation.Writable(work); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	live, proxy, err := s.StartProxy(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer proxy.Close()
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(filepath.Dir(c.Root), "bin")
	if err = os.Mkdir(bin, 0755); err != nil {
		t.Fatal(err)
	}
	if err = os.Symlink(exe, filepath.Join(bin, "openclaw")); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("AIDEV_OPENCLAW_DIRECT_GATEWAY", "1")
	env := []string{"TEST_OPENCLAW_PEER=1", "TEST_REQUIRE_UID=12345", "TEST_AGENT_DIR=" + c.AgentDir()}
	for k, v := range live.Environment {
		env = append(env, k+"="+v)
	}
	client, stop, err := openclaw.Start(ctx, env, work, live.Environment["OPENCLAW_GATEWAY_TOKEN"], true)
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	if client == nil {
		t.Fatal("missing direct connection")
	}
}
