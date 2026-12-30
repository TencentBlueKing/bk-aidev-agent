package platform

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"

	"aidev/adapter/internal/isolation"
)

// Mount paths are image-owned; never accept mount overrides in the profile.
func (c Config) mount(name string) string {
	base := c.mountBase
	if base == "" {
		base = "/app"
	}
	return filepath.Join(base, name)
}
func (c Config) Workspace(s Snapshot) (string, error) {
	if !c.Mounted {
		return filepath.Abs(filepath.Join(s.Path, "workspace"))
	}
	work := c.mount("workspace")
	d, err := volumeDir(work)
	if err != nil {
		return "", err
	}
	d.Close()
	return work, nil
}
func (c Config) AgentDir() string {
	if c.Engine != "openclaw" {
		return filepath.Join(c.Root, "runtime")
	}
	return c.mount("agent")
}
func (s Snapshot) SkillsChanged(previous Snapshot) bool { return s.skillKey != previous.skillKey }

func (c Config) stateDir() (string, error) {
	root := c.StateRoot()
	if !c.Persistent() {
		root = filepath.Join(c.Root, "openclaw-user")
	}
	for _, dir := range []string{filepath.Dir(root), root} {
		if err := os.Mkdir(dir, 0711); err != nil && !os.IsExist(err) {
			return "", err
		}
		d, err := volumeDir(dir)
		if err != nil {
			return "", err
		}
		d.Close()
		if err = isolation.PrepareVolumeParent(dir); err != nil {
			return "", err
		}
	}
	return filepath.Join(root, "state"), nil
}

func (c Config) mountProfile(cfg object, stage string, servers object) error {
	agents := section(cfg, "agents")
	set := func(v object) { v["workspace"] = c.AgentDir(); v["cwd"] = c.mount("workspace") }
	set(section(agents, "defaults"))
	if raw, ok := agents["entries"]; ok {
		entries, ok := raw.(object)
		if !ok {
			return invalid
		}
		for _, item := range entries {
			v, ok := item.(object)
			if !ok {
				return invalid
			}
			set(v)
		}
	}
	if raw, ok := agents["list"]; ok {
		entries, ok := raw.([]any)
		if !ok {
			return invalid
		}
		for _, item := range entries {
			v, ok := item.(object)
			if !ok {
				return invalid
			}
			set(v)
		}
	}
	sanitized := object{}
	for name, raw := range servers {
		srv, ok := raw.(object)
		if !ok {
			return invalid
		}
		copy := object{}
		for k, v := range srv {
			if k != "headers" {
				copy[k] = v
			}
		}
		sanitized[name] = copy
	}
	return writeJSON(filepath.Join(stage, "mcp.json"), object{"mcpServers": sanitized})
}

// Keep the mounted directory inode and unrelated project files intact. Stage
// on the same filesystem, then replace only the adapter-owned entries.
func (c Config) publish(revision string) error {
	if !c.Mounted {
		return activate(c.Root, revision)
	}
	if !c.Supported() || filepath.Clean(c.Root) == c.AgentDir() {
		return invalid
	}
	root, linked, err := c.publicationRoot()
	if err != nil {
		return err
	}
	lock, err := lockRoot(root, c.Identity())
	if err != nil {
		return err
	}
	defer lock.Close()
	if err = isolation.Traversable(c.Root); err != nil {
		return err
	}
	if err = isolation.PublishedDir(root); err != nil {
		return err
	}
	stage, err := os.MkdirTemp(root, ".publish-")
	if err != nil {
		return err
	}
	keep := false
	defer func() {
		if !keep {
			os.RemoveAll(stage)
		}
	}()
	backup := filepath.Join(stage, "old")
	if !linked {
		if err = os.Mkdir(backup, 0700); err != nil {
			return err
		}
	}
	names := []string{"SOUL.md", "skills", "openclaw.json", "mcp.json", "manifest.json"}
	switch c.Engine {
	case "opencode":
		names = []string{"opencode.json", "AGENTS.md", "skills", "manifest.json"}
	case "pi":
		names = []string{"models.json", "settings.json", "mcp.json", "AGENTS.md", "skills", "manifest.json"}
	case "hermes":
		names = []string{"config.yaml", "SOUL.md", "skills", "plugins", "manifest.json"}
	}
	if c.Engine == "openclaw" {
		// Only the old exact symlinks are managed. Leave real user content intact.
		for _, name := range []string{"plugins", "AGENTS.md"} {
			if st, e := os.Lstat(filepath.Join(root, name)); e == nil && st.Mode()&os.ModeSymlink != 0 {
				names = append(names, name)
			} else if e != nil && !os.IsNotExist(e) {
				return e
			}
		}
	}
	legacy := filepath.Join(root, ".revisions")
	legacyFound := false
	if st, e := os.Lstat(legacy); e == nil {
		if linked || c.Engine != "openclaw" || !st.IsDir() {
			return invalid
		}
		for _, name := range names {
			if target, e := os.Readlink(filepath.Join(root, name)); e == nil && target == filepath.Join(".revisions/current", name) {
				legacyFound = true
			}
		}
		if !legacyFound {
			return invalid
		}
		names = append(names, ".revisions")
	} else if !os.IsNotExist(e) {
		return e
	}
	base := filepath.Join(c.Root, revision)
	for _, name := range names {
		target := filepath.Join(root, name)
		st, e := os.Lstat(target)
		if e != nil && !os.IsNotExist(e) {
			return e
		}
		if e == nil && !st.Mode().IsRegular() && !st.IsDir() {
			link, err := os.Readlink(target)
			if !legacyFound || err != nil || link != filepath.Join(".revisions/current", name) {
				return invalid
			}
		}
		if c.Engine == "openclaw" && (name == ".revisions" || name == "plugins" || name == "AGENTS.md") {
			continue
		}
		src := filepath.Join(base, name)
		if c.Engine == "openclaw" && (name == "skills" || name == "SOUL.md") {
			src = filepath.Join(base, "workspace", name)
		}
		dst := filepath.Join(stage, name)
		if name == "skills" || name == "plugins" {
			dir, e := volumeDir(src)
			if e != nil {
				return e
			}
			remaining := int64(400 << 20)
			e = copyResource(context.Background(), dir, dst, &remaining, 0)
			dir.Close()
			if e != nil {
				return e
			}
		} else {
			data, e := os.ReadFile(src)
			if (name == "SOUL.md" || name == "AGENTS.md") && os.IsNotExist(e) {
				continue
			}
			if e != nil {
				return e
			}
			if err = os.WriteFile(dst, data, 0600); err != nil {
				return err
			}
		}
	}
	for _, name := range names {
		target := filepath.Join(stage, name)
		if _, err = os.Lstat(target); os.IsNotExist(err) {
			continue
		}
		if err = isolation.ReadOnly(target); err != nil {
			return err
		}
	}
	if linked {
		return c.publishLinked(root, stage, revision)
	}
	moved := []string{}
	installed := []string{}
	rollback := func(cause error) error {
		for _, name := range installed {
			if os.Rename(filepath.Join(root, name), filepath.Join(stage, name)) != nil {
				keep = true
			}
		}
		for _, name := range moved {
			if os.Rename(filepath.Join(backup, name), filepath.Join(root, name)) != nil {
				keep = true
			}
		}
		if keep {
			return errors.New("mounted configuration rollback incomplete")
		}
		return cause
	}
	for _, name := range names {
		target := filepath.Join(root, name)
		if err = os.Rename(target, filepath.Join(backup, name)); err == nil {
			moved = append(moved, name)
		} else if !os.IsNotExist(err) {
			return rollback(err)
		}
		if err = os.Rename(filepath.Join(stage, name), target); err == nil {
			installed = append(installed, name)
		} else if !os.IsNotExist(err) {
			return rollback(err)
		}
	}
	directory, err := volumeDir(root)
	if err != nil {
		return rollback(err)
	}
	err = directory.Sync()
	directory.Close()
	if err != nil {
		return rollback(err)
	}
	if err = activate(c.Root, revision); err != nil {
		return rollback(err)
	}
	return nil
}

var sessionCode = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$`)

func ValidSession(code string) bool {
	return sessionCode.MatchString(code) && !strings.Contains(code, "..")
}

// Mounted attachments live in the thread's directory. The engine's cwd is
// the separate project workspace and is never an attachment fallback.
func (c Config) SessionDir(work, thread string) (string, error) {
	if !c.Mounted {
		return work, nil
	}
	if !ValidSession(thread) {
		return "", invalid
	}
	root := c.mount(".storage/session")
	if _, err := os.Lstat(root); os.IsNotExist(err) && c.Ephemeral {
		root = filepath.Join(c.Root, "sessions")
	}
	path, e := c.makeSession(root, thread)
	if c.Ephemeral && (errors.Is(e, syscall.EROFS) || errors.Is(e, syscall.EACCES)) {
		return c.makeSession(filepath.Join(c.Root, "sessions"), thread)
	}
	return path, e
}
func (c Config) makeSession(root, thread string) (string, error) {
	for _, dir := range []string{filepath.Dir(root), root} {
		if err := os.Mkdir(dir, 0711); err != nil && !os.IsExist(err) {
			return "", err
		}
		d, err := volumeDir(dir)
		if err != nil {
			return "", err
		}
		d.Close()
		if err = isolation.PrepareVolumeParent(dir); err != nil {
			return "", err
		}
	}
	path := filepath.Join(root, thread)
	if err := os.Mkdir(path, 0700); err != nil && !os.IsExist(err) {
		return "", err
	}
	d, err := volumeDir(path)
	if err != nil {
		return "", err
	}
	d.Close()
	if err = isolation.Writable(path); err != nil {
		return "", err
	}
	return path, isolation.GrantAttachments(path)
}

func (c Config) Persistent() bool {
	return c.Mounted && c.Source == "agent_info" && !c.Ephemeral && c.Version != "draft"
}
func (c Config) StateRoot() string {
	if c.Persistent() {
		return c.mount(".storage/user")
	}
	return c.Root
}

func (c Config) prepareState() error {
	if !c.Persistent() || c.Engine == "openclaw" {
		return nil
	}
	for _, dir := range []string{c.mount(".storage"), c.StateRoot()} {
		if err := os.Mkdir(dir, 0711); err != nil && !os.IsExist(err) {
			return err
		}
		f, err := volumeDir(dir)
		if err != nil {
			return err
		}
		f.Close()
		if err = isolation.PrepareVolumeParent(dir); err != nil {
			return err
		}
	}
	return nil
}

func engineDir(path string) error {
	if err := os.Mkdir(path, 0700); err != nil && !os.IsExist(err) {
		return err
	}
	f, err := volumeDir(path)
	if err != nil {
		return err
	}
	f.Close()
	return isolation.Writable(path)
}
