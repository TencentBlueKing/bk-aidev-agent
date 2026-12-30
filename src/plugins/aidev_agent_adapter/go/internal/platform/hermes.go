package platform

import (
	"context"
	"crypto/sha256"
	_ "embed"
	"errors"
	"fmt"
	"io/fs"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"

	"aidev/adapter/internal/isolation"
	"golang.org/x/sys/unix"
)

// Hermes loads these native registration hooks from HERMES_HOME. The Go
// adapter owns the ACP transport, authorization and all upstream requests.
//go:embed hermes/builtin_plugin.py
var hermesBuiltin []byte

//go:embed hermes/otel_plugin.py
var hermesObserver []byte

func observerManifest() object {
	return object{"name": "aidev-observe", "version": "1.0.0", "description": "AIDev provider attempt observer", "provides_hooks": []string{"pre_api_request", "post_api_request", "api_request_error"}}
}
func hermesRevision() string {
	var b strings.Builder
	_ = encodeValue(&b, observerManifest())
	h := sha256.New()
	h.Write(hermesObserver)
	h.Write(hermesBuiltin)
	h.Write([]byte(b.String()))
	return fmt.Sprintf("%x", h.Sum(nil))
}
func renderHermes(stage, final string, cfg, servers object, model string, vision bool) (map[string]string, error) {
	_, builtin := servers[builtinName]
	delete(servers, builtinName)
	cfg["mcp_servers"] = servers
	if model != "" {
		// The inbound model object also holds the upstream address and credentials.
		cfg["model"] = object{"provider": "custom:bkaidev", "default": model, "supports_vision": vision}
		section(cfg, "providers")["bkaidev"] = object{"api": "http://127.0.0.1:0/v1", "default_model": model, "transport": "chat_completions", "discover_models": false, "session_affinity_header": "X-AIDev-Hermes-Session"}
	}
	for _, item := range []struct {
		path   string
		values object
	}{
		{"model_catalog", object{"enabled": false}}, {"models_dev", object{"url": "http://127.0.0.1:1/models.dev"}},
		{"updates", object{"check": false}}, {"telemetry.shared_metrics", object{"enabled": false, "send": false}},
		{"auxiliary.title_generation", object{"enabled": false, "model_upgrade_enabled": false}}, {"auth", object{"adopt_external_logins": false}},
	} {
		node := cfg
		for _, part := range strings.Split(item.path, ".") {
			setDefault(node, part, object{})
			node, _ = node[part].(object)
			if node == nil {
				break
			}
		}
		if node != nil {
			for k, v := range item.values {
				setDefault(node, k, v)
			}
		}
	}
	add := func(manifest object, src []byte) error {
		name := manifest["name"].(string)
		if err := addPath(section(cfg, "plugins"), "enabled", name); err != nil {
			return err
		}
		dir := filepath.Join(stage, "plugins", name)
		if err := os.MkdirAll(dir, 0700); err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(dir, "__init__.py"), src, 0600); err != nil {
			return err
		}
		return writeJSON(filepath.Join(dir, "plugin.yaml"), manifest)
	}
	if err := add(observerManifest(), hermesObserver); err != nil {
		return nil, err
	}
	if builtin {
		setDefault(section(cfg, "platform_toolsets"), "acp", []string{"hermes-acp", "aidev_tools"})
		if err := add(object{"name": "aidev-runtime", "version": "1.0.0", "description": "AIDev built-in MCP client"}, hermesBuiltin); err != nil {
			return nil, err
		}
	}
	// JSON is valid YAML and avoids implicit scalar coercion in user settings.
	return map[string]string{"HERMES_HOME": final}, writeJSON(filepath.Join(stage, "config.yaml"), cfg)
}

func (p *ModelProxy) HermesModel() string { return p.route.model }

// Keep mutable state.db, history and user skills in the same directory
// across turns. Only attach private copies, never the immutable snapshot.
type hermesHome struct {
	profile  string
	digest   [32]byte
	affinity hermesAffinity
	lock     *os.File
	links    map[string]hermesLink
}

func (h *hermesHome) intact(s Snapshot) bool {
	for dest, link := range h.links {
		if !link.matches(dest) {
			return false
		}
	}
	current, e := managedDigest(h.profile, "hermes")
	if e != nil || current != h.digest {
		return false
	}
	current, e = managedDigest(s.Path, "hermes")
	return e == nil && current == s.files
}
func (h *hermesHome) release() {
	if h.affinity.socket != nil {
		h.affinity.socket.Close()
	}
	if h.affinity.shortDir != "" {
		os.RemoveAll(h.affinity.shortDir)
	}
	for dest, link := range h.links {
		if link.matches(dest) {
			unix.Unlinkat(int(link.parent.Fd()), filepath.Base(dest), 0)
		}
		link.parent.Close()
	}
	h.lock.Close()
}
func privateDir(path string) error {
	if e := os.Mkdir(path, 0700); e != nil && !os.IsExist(e) {
		return e
	}
	st, e := os.Lstat(path)
	if e != nil || !st.IsDir() || st.Mode().Perm()&0077 != 0 || int(st.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
		return invalid
	}
	return nil
}
func lockHermes(ctx context.Context, home string) (*hermesHome, error) {
	f, err := os.OpenFile(home, os.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW, 0)
	if err != nil {
		return nil, err
	}
	for {
		if err = ctx.Err(); err != nil {
			break
		}
		err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			return &hermesHome{lock: f, links: map[string]hermesLink{}}, nil
		}
		if err != syscall.EWOULDBLOCK {
			break
		}
		select {
		case <-ctx.Done():
		case <-time.After(25 * time.Millisecond):
		}
	}
	f.Close()
	return nil, err
}

// Keep the parent descriptor pinned. A child may rename a writable skills
// directory; teardown must never follow a replacement directory or symlink.
type hermesLink struct {
	parent *os.File
	target string
}

func (l hermesLink) matches(dest string) bool {
	current, err := os.Lstat(filepath.Dir(dest))
	original, e := l.parent.Stat()
	if err != nil || e != nil || !os.SameFile(current, original) {
		return false
	}
	b := make([]byte, len(l.target)+1)
	n, e := unix.Readlinkat(int(l.parent.Fd()), filepath.Base(dest), b)
	return e == nil && string(b[:n]) == l.target
}

var retiredProfile = regexp.MustCompile(`^\.hermes-[0-9]{1,10}$`)

// Only remove links in the Adapter's exact generated namespace. Never follow
// a link or unlink a regular user file, even after a previous process died.
func (h *hermesHome) detachOld(parent *os.File, rel string) error {
	return h.detach(parent, rel, false)
}
func (h *hermesHome) detach(parent *os.File, rel string, optional bool) error {
	base := filepath.Base(rel)
	buf := make([]byte, 4096)
	n, e := unix.Readlinkat(int(parent.Fd()), base, buf)
	if e == unix.ENOENT {
		return nil
	}
	if e != nil {
		return e
	}
	if n == len(buf) || !filepath.IsAbs(string(buf[:n])) {
		if optional {
			return nil
		}
		return invalid
	}
	target := string(buf[:n])
	root := filepath.Dir(filepath.Dir(h.profile))
	suffix, e := filepath.Rel(root, target)
	if e != nil {
		return invalid
	}
	first, _, _ := strings.Cut(suffix, "/")
	if !retiredProfile.MatchString(first) || target != filepath.Join(root, first, "profile", rel) {
		if optional {
			return nil
		}
		return invalid
	}
	return unix.Unlinkat(int(parent.Fd()), base, 0)
}

func (h *hermesHome) seedCache() error {
	const name = "models_dev_cache.json"
	fd, e := unix.Openat(int(h.lock.Fd()), name, unix.O_WRONLY|unix.O_CREAT|unix.O_NONBLOCK|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0600)
	if e != nil {
		return e
	}
	f := os.NewFile(uintptr(fd), name)
	defer f.Close()
	st, e := f.Stat()
	if e != nil || !st.Mode().IsRegular() || st.Sys().(*syscall.Stat_t).Nlink != 1 {
		return invalid
	}
	if st.Size() != 0 {
		return nil
	}
	if isolation.Active() {
		if e = isolation.AssignEngine(f); e != nil {
			return e
		}
	}
	_, e = f.WriteString(`{"bkaidev":{"name":"bkaidev","models":{}}}` + "\n")
	return e
}

func (h *hermesHome) attach(home, dir, rel string) error {
	target := filepath.Join(dir, rel)
	dest := filepath.Join(home, rel)
	parent, err := volumeDir(filepath.Dir(dest))
	if err != nil {
		return err
	}
	if err = h.detachOld(parent, rel); err != nil {
		parent.Close()
		return err
	}
	if err = unix.Symlinkat(target, int(parent.Fd()), filepath.Base(dest)); err != nil {
		parent.Close()
		return err
	}
	h.links[dest] = hermesLink{parent, target}
	return nil
}
func (p *ModelProxy) prepareHermes(ctx context.Context, s *Snapshot) error {
	root := p.route.config.Root
	home := filepath.Join(p.route.config.StateRoot(), "hermes-runtime")
	prepareDir := privateDir
	if p.route.config.Mounted {
		prepareDir = engineDir
	}
	env := hermesEnv(root, home)
	for _, dir := range env {
		if err := prepareDir(dir); err != nil {
			return err
		}
	}
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	h, err := lockHermes(ctx, home)
	if err != nil {
		return err
	}
	p.hermes = h
	if err = EnsureHermesSocketFree(filepath.Join(home, "gateway.sock")); err != nil {
		return err
	}
	for _, name := range []string{"state.db", "state.db-wal", "state.db-shm", "state.db-journal", "models_dev_cache.json"} {
		st, e := os.Lstat(filepath.Join(home, name))
		if os.IsNotExist(e) {
			continue
		}
		if e != nil || !st.Mode().IsRegular() || st.Sys().(*syscall.Stat_t).Nlink != 1 {
			return invalid
		}
	}
	h.affinity.listen(p.dir, env)
	digest, err := managedDigest(s.Path, "hermes")
	if err != nil || digest != s.files {
		return invalid
	}
	cfg, err := readProfile(s.Path, "config.yaml")
	if err != nil {
		return err
	}
	if p.route.model != "" {
		section(section(cfg, "providers"), "bkaidev")["api"] = "http://" + p.host + "/" + p.key + "/v1"
	}
	// The stock ACP viewer can spawn a detached gateway that caches this
	// generation's ephemeral proxy URLs. Let Hermes retire it after the last
	// viewer disconnects. Preserve explicit native settings and managed mode.
	if p.route.config.ManagedHermes() == nil {
		if current, exists := cfg["gateway"]; exists {
			if gateway, ok := current.(object); ok {
				setDefault(gateway, "unmanaged_idle_exit_seconds", 1)
			}
		} else {
			cfg["gateway"] = object{"unmanaged_idle_exit_seconds": 1}
		}
	}
	servers := section(cfg, "mcp_servers")
	if err = p.installMCP(object{"mcp": object{"servers": servers}}); err != nil {
		return err
	}
	if p.builtin != nil {
		env["AIDEV_HERMES_BUILTIN_MCP"] = servers[builtinName].(object)["url"].(string)
		delete(servers, builtinName)
	}
	h.profile = filepath.Join(p.dir, "profile")
	if err = os.Mkdir(h.profile, 0700); err != nil {
		return err
	}
	if err = writeJSON(filepath.Join(h.profile, "config.yaml"), cfg); err != nil {
		return err
	}
	if err = h.archivePythonHome(); err != nil {
		return err
	}
	if err = h.attach(home, h.profile, "config.yaml"); err != nil {
		return err
	}
	for _, name := range []string{"SOUL.md", "skills", "plugins"} {
		src := filepath.Join(s.Path, name)
		if _, err = os.Lstat(src); os.IsNotExist(err) && name == "SOUL.md" {
			if e := h.detachOld(h.lock, name); e != nil {
				return e
			}
			continue
		}
		if err = filepath.WalkDir(src, func(path string, d fs.DirEntry, e error) error {
			if e != nil {
				return e
			}
			rel, e := filepath.Rel(s.Path, path)
			if e != nil {
				return e
			}
			dest := filepath.Join(h.profile, rel)
			if d.IsDir() {
				return os.Mkdir(dest, 0700)
			}
			info, e := d.Info()
			if e != nil || !info.Mode().IsRegular() {
				return invalid
			}
			data, e := os.ReadFile(path)
			if e != nil {
				return e
			}
			return os.WriteFile(dest, data, info.Mode().Perm()&0700)
		}); err != nil {
			return err
		}
		if name == "SOUL.md" {
			if err = h.attach(home, h.profile, name); err != nil {
				return err
			}
			continue
		}
		if err = prepareDir(filepath.Join(home, name)); err != nil {
			return err
		}
		parent, e := volumeEntry(h.lock, name, true)
		if e != nil {
			return e
		}
		defer parent.Close()
		previous, e := parent.ReadDir(-1)
		if e != nil {
			return e
		}
		for _, entry := range previous {
			if entry.Type()&os.ModeSymlink != 0 {
				if e = h.detach(parent, filepath.Join(name, entry.Name()), true); e != nil {
					return e
				}
			}
		}
		entries, e := os.ReadDir(filepath.Join(h.profile, name))
		if e != nil {
			return e
		}
		for _, entry := range entries {
			if err = h.attach(home, h.profile, filepath.Join(name, entry.Name())); err != nil {
				return err
			}
		}
	}
	if err = h.seedCache(); err != nil {
		return err
	}
	if p.route.config.Mounted {
		if err = isolation.Traversable(p.dir); err != nil {
			return err
		}
		if err = isolation.ReadOnly(h.profile); err != nil {
			return err
		}
	}
	h.digest, err = managedDigest(h.profile, "hermes")
	if err != nil {
		return err
	}
	s.Environment = env
	return nil
}

// Called only under the runtime home lease. Never signal a PID obtained
// from a socket. In particular an auto-spawned daemon is not our child.
func EnsureHermesSocketFree(socket string) error {

	// Only reclaim a refused socket owned by the engine while the home lease is held.
	if st, e := os.Lstat(socket); !os.IsNotExist(e) {
		uid, err := isolation.EngineUID()
		if e != nil || err != nil || st.Mode()&os.ModeSocket == 0 || st.Sys().(*syscall.Stat_t).Uid != uid {
			return invalid
		}
		conn, dialErr := net.DialTimeout("unix", socket, 200*time.Millisecond)
		if dialErr == nil {
			conn.Close()
			return invalid
		}
		if !errors.Is(dialErr, syscall.ECONNREFUSED) {
			return invalid
		}
		if now, e := os.Lstat(socket); e != nil || !os.SameFile(st, now) || os.Remove(socket) != nil {
			return invalid
		}
	}
	return nil
}
