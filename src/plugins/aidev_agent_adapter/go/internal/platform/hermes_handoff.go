package platform

import (
	"context"
	"os"
	"path/filepath"
	"regexp"
	"syscall"
	"time"

	"aidev/adapter/internal/isolation"
)

var builtinPath = regexp.MustCompile("^/[0-9a-f]{32}$")
var affinityDir = regexp.MustCompile("^aidev-affinity-[0-9]{1,10}$")

func hermesEnv(root, home string) map[string]string {
	return map[string]string{"HERMES_HOME": home, "TMPDIR": filepath.Join(root, "hermes-tmp"), "XDG_CACHE_HOME": filepath.Join(root, "hermes-cache")}
}

func runtimeDirectory(dir string) (*syscall.Stat_t, error) {
	f, e := volumeDir(dir)
	if e != nil {
		return nil, e
	}
	defer f.Close()
	st, e := f.Stat()
	if e != nil || st.Mode().Perm()&0022 != 0 || int(st.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
		return nil, invalid
	}
	return st.Sys().(*syscall.Stat_t), nil
}

// Export only the idle local endpoints and immutable file identities. External
// MCP clients cache generation-specific sessions and require a fresh gateway.
func (p *ModelProxy) HermesTransfer(s Snapshot, command [32]byte) *isolation.Handoff {
	p.gate.Lock()
	defer p.gate.Unlock()
	h := p.hermes
	if h == nil || h.affinity.socket == nil || !p.idle || p.closing || p.requests != 0 || p.active() || len(p.route.mcp) != 0 || !h.intact(s) {
		return nil
	}
	stat, e := runtimeDirectory(p.dir)
	if e != nil {
		return nil
	}
	c := p.route.config
	lease := &isolation.HermesLease{Command: command, Profile: h.digest, Files: s.files, Revision: s.Revision, Scope: c.Identity(), Generation: c.Generation, Key: p.key, Home: s.Environment["HERMES_HOME"], Observer: h.affinity.socket.LocalAddr().String(), Device: uint64(stat.Dev), Inode: uint64(stat.Ino)}
	if p.builtin != nil {
		for path := range p.routes {
			lease.Builtin = path
		}
		if !builtinPath.MatchString(lease.Builtin) {
			return nil
		}
	}
	return &isolation.Handoff{Engine: "hermes", Hermes: lease, Root: c.Root, Path: p.dir, Model: p.listener, Observer: h.affinity.socket}
}

// Resume only after fresh synchronization. Never accept an endpoint, token,
// tool catalog, environment or platform authorization from the previous run.
func (s Snapshot) ResumeHermes(ctx, acquire context.Context, in *isolation.Handoff) (Snapshot, *ModelProxy, error) {
	l := in.Hermes
	if l == nil || in.Observer == nil || in.Model == nil || s.route == nil || len(s.route.mcp) != 0 || s.Revision != l.Revision || s.files != l.Files {
		return s, nil, invalid
	}
	c := s.route.config
	if c.Engine != "hermes" || c.Identity() != l.Scope || c.Generation != l.Generation || c.Root != in.Root || filepath.Dir(in.Path) != c.Root || !retiredProfile.MatchString(filepath.Base(in.Path)) || l.Home != filepath.Join(c.StateRoot(), "hermes-runtime") {
		return s, nil, invalid
	}
	if !mountedRevision.MatchString(l.Key) || (s.route.builtin != nil) != (l.Builtin != "") || l.Builtin != "" && !builtinPath.MatchString(l.Builtin) {
		return s, nil, invalid
	}
	stat, e := runtimeDirectory(in.Path)
	if e != nil || uint64(stat.Dev) != l.Device || uint64(stat.Ino) != l.Inode {
		return s, nil, invalid
	}
	ln := in.Model
	in.Model = nil
	return s.startProxy(ctx, acquire, ln, in)
}

func (p *ModelProxy) restoreHermes(ctx context.Context, s *Snapshot, in *isolation.Handoff) error {
	l := in.Hermes
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	h, e := lockHermes(ctx, l.Home)
	if e != nil {
		return e
	}
	// Before validation, release only descriptors. No files or links belong to
	// this generation until every entry agrees with the inherited profile.
	defer func() {
		if p.hermes == nil {
			for _, link := range h.links {
				link.parent.Close()
			}
			h.lock.Close()
		}
	}()
	h.profile = filepath.Join(in.Path, "profile")
	h.digest = l.Profile
	if !h.intact(*s) {
		return invalid
	}
	for _, name := range []string{"config.yaml", "SOUL.md", "skills", "plugins"} {
		var names []string
		if name == "skills" || name == "plugins" {
			entries, e := os.ReadDir(filepath.Join(h.profile, name))
			if e != nil {
				return e
			}
			for _, entry := range entries {
				names = append(names, filepath.Join(name, entry.Name()))
			}
		} else {
			if _, e := os.Lstat(filepath.Join(h.profile, name)); name == "SOUL.md" && os.IsNotExist(e) {
				continue
			}
			names = []string{name}
		}
		for _, rel := range names {
			dest := filepath.Join(l.Home, rel)
			parent, e := volumeDir(filepath.Dir(dest))
			if e != nil {
				return e
			}
			link := hermesLink{parent, filepath.Join(h.profile, rel)}
			h.links[dest] = link
			if !link.matches(dest) {
				return invalid
			}
		}
	}
	env := hermesEnv(in.Root, l.Home)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["AIDEV_HERMES_OBSERVER_SOCKET"] = l.Observer
	if l.Observer != filepath.Join(in.Path, "a.sock") {
		dir := filepath.Dir(l.Observer)
		if filepath.Dir(dir) != "/tmp" || !affinityDir.MatchString(filepath.Base(dir)) || l.Observer != filepath.Join(dir, "a.sock") {
			return invalid
		}
		tmp, e := filepath.EvalSymlinks("/tmp")
		if e != nil {
			return e
		}
		if _, e = runtimeDirectory(filepath.Join(tmp, filepath.Base(dir))); e != nil {
			return e
		}
		h.affinity.shortDir = dir
	}
	if st, e := os.Lstat(l.Observer); e != nil || st.Mode()&os.ModeSocket == 0 {
		return invalid
	}
	p.key = l.Key
	if e = p.installMCP(object{}); e != nil {
		return e
	}
	if p.builtin != nil {
		p.routes = map[string]destination{l.Builtin: {}}
		env["AIDEV_HERMES_BUILTIN_MCP"] = "http://" + p.host + l.Builtin
	}
	if p.route.model != "" {
		cfg, e := readProfile(h.profile, "config.yaml")
		if e != nil || section(section(cfg, "providers"), "bkaidev")["api"] != "http://"+p.host+"/"+p.key+"/v1" {
			return invalid
		}
	}
	h.affinity.socket = in.Observer
	in.Observer = nil
	h.affinity.bind("")
	s.Environment = env
	p.hermes = h
	p.dir = in.Path
	p.idle = true
	return nil
}
