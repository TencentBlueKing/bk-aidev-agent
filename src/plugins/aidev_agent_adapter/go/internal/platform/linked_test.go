package platform

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func linkImage(t *testing.T, c Config) string {
	t.Helper()
	root := c.mount(".agent-config")
	must(t, os.Mkdir(root, 0700))
	must(t, os.Rename(c.AgentDir(), c.mount("original")))
	must(t, os.Symlink(filepath.Join(root, "current"), c.AgentDir()))
	return root
}

func TestMountedLinkedSwitchAndRestore(t *testing.T) {
	c, first, next := MountedFixture(t)
	root := linkImage(t, c)
	must(t, c.publish(first.Revision))
	check := func(s Snapshot) {
		t.Helper()
		link, e := os.Readlink(c.AgentDir())
		if e != nil || link != filepath.Join(root, "current") {
			t.Fatal("image link changed")
		}
		dest, e := os.Readlink(link)
		if e != nil || dest != s.Revision {
			t.Fatal("revision not active")
		}
		manifest, e := readProfile(c.AgentDir(), "manifest.json")
		if e != nil || manifest["revision"] != s.Revision {
			t.Fatal("manifest")
		}
		for _, file := range []string{"skills", "SOUL.md", "mcp.json", "openclaw.json"} {
			if _, err := os.Stat(filepath.Join(c.AgentDir(), file)); err != nil {
				t.Fatal(file)
			}
		}
	}
	check(first)
	_, second := next(false)
	check(second)
	must(t, c.publish(first.Revision))
	check(first)
	must(t, os.Remove(filepath.Join(c.Root, "current")))
	must(t, os.Mkdir(filepath.Join(c.Root, "current"), 0700))
	if c.publish(second.Revision) == nil {
		t.Fatal("ignored private activation failure")
	}
	check(first)
}
func TestMountedLinkedRefusesTampering(t *testing.T) {
	c, first, next := MountedFixture(t)
	root := linkImage(t, c)
	must(t, c.publish(first.Revision))
	_, second := next(false)
	must(t, os.WriteFile(filepath.Join(root, first.Revision, "openclaw.json"), []byte("changed"), 0600))
	if c.publish(first.Revision) == nil {
		t.Fatal("reused changed profile")
	}
	target, e := os.Readlink(filepath.Join(root, "current"))
	if e != nil || target != second.Revision {
		t.Fatal("changed live revision")
	}
	c.Agent = "different"
	if c.publish(second.Revision) == nil {
		t.Fatal("wrong identity")
	}
}
func TestMountedLinkedRejectsUnexpectedLayout(t *testing.T) {
	for _, kind := range []string{"ephemeral", "relative", "missing", "linked-root", "foreign-current", "nested-link", "plain-current", "unknown"} {
		t.Run(kind, func(t *testing.T) {
			c, s, _ := MountedFixture(t)
			root := linkImage(t, c)
			current := filepath.Join(root, "current")
			switch kind {
			case "ephemeral":
				c.Ephemeral = true
			case "relative":
				must(t, os.Remove(c.AgentDir()))
				must(t, os.Symlink(".agent-config/current", c.AgentDir()))
			case "missing":
				must(t, os.Remove(root))
			case "linked-root":
				must(t, os.Remove(root))
				must(t, os.Symlink(c.Root, root))
			case "foreign-current":
				must(t, os.Symlink(c.Root, current))
			case "nested-link":
				name := strings.Repeat("f", 64)
				must(t, os.Symlink(c.Root, filepath.Join(root, name)))
				must(t, os.Symlink(name, current))
			case "plain-current":
				must(t, os.Mkdir(current, 0700))
			case "unknown":
				c.Source = "preview"
			}
			if c.publish(s.Revision) == nil {
				t.Fatal("accepted unsupported layout")
			}
			if kind == "missing" {
				if _, err := os.Lstat(root); !os.IsNotExist(err) {
					t.Fatal("created missing image root")
				}
			}
		})
	}
}

func TestMountedLinkedMCPGeneration(t *testing.T) {
	c, s, next := MountedFixture(t)
	root := linkImage(t, c)
	must(t, c.publish(s.Revision))
	_, p, e := s.StartProxy(context.Background())
	must(t, e)
	defer p.Close()
	check := func() {
		cfg, e := readProfile(c.AgentDir(), "mcp.json")
		must(t, e)
		server := section(section(cfg, "mcpServers"), builtinName)
		url, _ := server["url"].(string)
		if !strings.HasPrefix(url, "http://"+p.host+"/mcp/") || server["headers"] != nil {
			t.Fatal("inactive MCP route or leaked headers")
		}
	}
	check()
	private, e := os.ReadFile(filepath.Join(s.Path, "mcp.json"))
	must(t, e)
	if strings.Contains(string(private), p.host) {
		t.Fatal("mutable listener in snapshot")
	}
	_, other := next(false)
	if p.RefreshMountedMCP(s) == nil {
		t.Fatal("stale generation rebound")
	}
	must(t, c.publish(s.Revision))
	must(t, p.RefreshMountedMCP(s))
	check()
	must(t, c.publish(other.Revision))
	path := filepath.Join(root, s.Revision, "mcp.json")
	must(t, os.Remove(path))
	must(t, os.Symlink(filepath.Join(s.Path, "mcp.json"), path))
	if c.publish(s.Revision) == nil {
		t.Fatal("followed symlink")
	}
}
