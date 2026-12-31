package platform

import (
	"aidev/adapter/internal/isolation"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"golang.org/x/sys/unix"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"

	"aidev/adapter/internal/telemetry"
)

// Copies of a restored snapshot must share the newly authorized destinations.
func (s Snapshot) TraceTargets() []telemetry.Target {
	if s.targets == nil {
		return nil
	}
	targets, _ := s.targets.Load().([]telemetry.Target)
	return append([]telemetry.Target(nil), targets...)
}

type Snapshot struct {
	discovery       *telemetry.DiscoveryTracker
	subject         AgentIdentity
	receiver        *telemetry.Receiver
	targets         *atomic.Value
	framework       string
	skillKey        string
	route           *modelRoute
	SupportVision   bool `json:"-"`
	requestRevision string
	grants          authorization
	files           [32]byte
	version         string
	identity        string
	Revision        string            `json:"revision"`
	Path            string            `json:"path"`
	Environment     map[string]string `json:"environment"`
}

func (s *Snapshot) BindDiscovery(d *telemetry.DiscoveryTracker) { s.discovery = d }
func lockRoot(root, identity string) (*os.File, error) {
	abs, err := filepath.Abs(root)
	if err != nil || abs == "/" || root == "." || root == "" {
		return nil, invalid
	}
	for p := abs; p != "/"; p = filepath.Dir(p) {
		st, err := os.Lstat(p)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil || !st.IsDir() {
			return nil, invalid
		}
	}
	if err = os.MkdirAll(abs, 0700); err != nil {
		return nil, err
	}
	d, err := volumeDir(abs)
	if err != nil {
		return nil, err
	}
	defer d.Close()
	st, err := d.Stat()
	if err != nil {
		return nil, err
	}
	if err = isolation.CheckOwner(st); err != nil {
		return nil, err
	}
	fd, err := unix.Openat(int(d.Fd()), ".sync.lock", unix.O_WRONLY|unix.O_CREAT|unix.O_NONBLOCK|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0600)
	if err != nil {
		return nil, err
	}
	lock := os.NewFile(uintptr(fd), ".sync.lock")
	ok := false
	defer func() {
		if !ok {
			lock.Close()
		}
	}()
	if err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return nil, err
	}
	ls, err := lock.Stat()
	if err != nil || !ls.Mode().IsRegular() || ls.Sys().(*syscall.Stat_t).Nlink != 1 || isolation.CheckOwner(ls) != nil {
		return nil, isolation.ErrMigration
	}
	owner, err := volumeEntry(d, "owner.json", false)
	if err != nil && !os.IsNotExist(err) {
		return nil, isolation.ErrMigration
	}
	if owner != nil {
		defer owner.Close()
		meta, e := owner.Stat()
		if e != nil || meta.Sys().(*syscall.Stat_t).Nlink != 1 || meta.Size() > 4096 || isolation.CheckOwner(meta) != nil {
			return nil, isolation.ErrMigration
		}
		raw, e := io.ReadAll(io.LimitReader(owner, 4097))
		var saved struct{ Identity string }
		if e != nil || json.Unmarshal(raw, &saved) != nil || saved.Identity != identity {
			return nil, invalid
		}
	}
	if err = isolation.Reclaim(d, true, 0700); err != nil {
		return nil, err
	}
	st, err = d.Stat()
	if err != nil || st.Mode().Perm()&0022 != 0 {
		return nil, invalid
	}
	if err = isolation.Reclaim(lock, false, 0600); err != nil {
		return nil, err
	}
	if owner != nil {
		if err = isolation.Reclaim(owner, false, 0600); err != nil {
			return nil, err
		}
	} else {
		n, e := unix.Openat(int(d.Fd()), "owner.json", unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_CLOEXEC, 0600)
		if e != nil {
			return nil, e
		}
		f := os.NewFile(uintptr(n), "owner.json")
		e = json.NewEncoder(f).Encode(map[string]string{"identity": identity})
		if closeErr := f.Close(); e != nil || closeErr != nil {
			return nil, invalid
		}
	}
	ok = true
	return lock, nil
}

func writeJSON(path string, v any) error {
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, data, 0600)
}

// Reject tampered or additional files before reusing an immutable snapshot.
func verify(stage, final, engine string) error {
	return verifyTree(stage, final, engine, false)
}
func verifyTree(stage, final, engine string, replaceMCP bool) error {
	if isolation.Active() {
		if err := restoreSnapshotModes(stage, final, engine, replaceMCP); err != nil {
			return err
		}
	}
	for _, root := range []string{stage, final} {
		err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
			if err != nil {
				return err
			}
			rel, err := filepath.Rel(root, p)
			if err != nil {
				return err
			}
			// The engine may create user files in workspace. Only OpenClaw
			// owns managed children there, namely SOUL.md and skills.
			if !managed(rel, engine) {
				if d.IsDir() {
					return filepath.SkipDir
				}
				return nil
			}
			a, b := filepath.Join(stage, rel), filepath.Join(final, rel)
			left, err := os.Lstat(a)
			if err != nil {
				return err
			}
			right, err := os.Lstat(b)
			if err != nil || left.Mode() != right.Mode() {
				return invalid
			}
			if left.IsDir() {
				return nil
			}
			if !left.Mode().IsRegular() || right.Sys().(*syscall.Stat_t).Nlink != 1 {
				return invalid
			}
			// Only the public linked copy replaces this regular file with
			// the trusted staged version before activation. Never reuse its bytes.
			if replaceMCP && rel == "mcp.json" {
				return nil
			}
			if root == stage {
				first, err := os.ReadFile(a)
				if err != nil {
					return err
				}
				second, err := os.ReadFile(b)
				if err != nil || !bytes.Equal(first, second) {
					return invalid
				}
			}
			return nil
		})
		if err != nil {
			return err
		}
	}
	return nil
}

func (cl *Client) Sync(ctx context.Context) (Snapshot, error) {
	var empty Snapshot
	c := cl.c
	if !c.Supported() || (c.Engine != "hermes" && c.HermesModel) {
		return empty, invalid
	}
	if err := c.PrepareMigration(nil); err != nil {
		return empty, err
	}
	lock, err := lockRoot(c.Root, c.Identity())
	if err != nil {
		return empty, err
	}
	defer lock.Close()
	data, err := cl.fetch(ctx, false)
	if err != nil {
		return empty, err
	}
	if data.Runtime {
		if !c.Supported() {
			return empty, invalid
		}
		data.builtin, err = runtimeBinding(data)
		if err != nil {
			return empty, telemetry.Failure(ctx, "invalid_mcp", err)
		}
	}
	text := ""
	if c.IncludePrompt == nil || *c.IncludePrompt {
		text, err = prompt(data.Prompt)
		if err != nil {
			return empty, telemetry.Failure(ctx, "invalid_prompt", err)
		}
	}
	servers, err := c.servers(ctx, data.Servers)
	if err != nil {
		return empty, telemetry.Failure(ctx, "invalid_mcp", err)
	}
	destinations := map[string]destination{}
	if c.Supported() {
		for _, srv := range data.Servers {
			if entry, ok := servers[srv.Code].(object); ok && entry["url"] == placeholder {
				destinations[srv.Code] = newDestination(srv)
			}
		}
		if data.Runtime && (c.Engine == "openclaw" || c.Engine == "hermes") {
			servers[builtinName] = object{"transport": "streamable-http", "url": placeholder}
		}
		if data.Runtime && c.Engine == "opencode" {
			servers[builtinName] = object{"type": "remote", "url": placeholder}
		}
	}
	stage, err := os.MkdirTemp(c.Root, ".staging-")
	if err != nil {
		return empty, err
	}
	defer os.RemoveAll(stage)
	workspace := filepath.Join(stage, "workspace")
	if err = os.Mkdir(workspace, 0700); err != nil {
		return empty, err
	}
	base, filename := stage, "AGENTS.md"
	if c.Engine == "hermes" {
		filename = "SOUL.md"
	}
	if c.Engine == "openclaw" {
		base, filename = workspace, "SOUL.md"
	}
	if strings.TrimSpace(text) != "" {
		if err = os.WriteFile(filepath.Join(base, filename), []byte(text), 0600); err != nil {
			return empty, err
		}
	}
	skills := filepath.Join(base, "skills")
	if err = os.Mkdir(skills, 0700); err != nil {
		return empty, err
	}
	versions, err := cl.install(ctx, skills, data.Skills)
	if err != nil {
		return empty, telemetry.Failure(ctx, "invalid_skill", err)
	}
	model, vision, err := c.model(data)
	if err != nil {
		return empty, telemetry.Failure(ctx, "model_missing", err)
	}
	route, err := cl.modelRoute(data, model)
	if err != nil {
		return empty, err
	}
	if route != nil || c.Mounted || c.Engine == "hermes" || c.Engine == "pi" || c.Engine == "openclaw" || len(destinations) > 0 || data.Runtime {
		if route == nil {
			route = &modelRoute{config: c}
			route.token.Store(cl.token)
		}
		route.mcp = destinations
		route.builtin = data.builtin
		route.platformTransport = cl.http.Transport
		route.secret = cl.secret
	}
	requestRevision, err := c.requestRevision(data, text, model, servers, versions, skills)
	if err != nil {
		return empty, err
	}
	skillKey, err := skillDigest(skills)
	if err != nil {
		return empty, err
	}
	framework := ""
	if data.Framework != nil {
		framework = *data.Framework
	}
	// Separate renderer namespaces avoid reusing files written in another layout.
	renderer := "go-v1"
	if c.Supported() && model != "" {
		renderer = "go-v2-loopback"
	}
	if len(destinations) > 0 || data.Runtime {
		renderer = "go-v3-mcp-" + requestRevision
	}
	if c.Engine == "openclaw" {
		renderer = fmt.Sprintf("go-v4-claw-%g-%s", c.Timeout, requestRevision)
	}
	if c.Engine == "hermes" {
		renderer = "go-hermes-v1-" + requestRevision
	}
	fingerprint, err := json.Marshal([]any{renderer, requestRevision, c.Generation, data.Model, data.PromptSetting, c.Identity(), c.Version, framework, text, servers, versions, c.Native, c.Provider, model, vision})
	if err != nil {
		return empty, err
	}
	if c.Mounted {
		fingerprint = append(fingerprint, []byte("mounted-"+c.Engine+"-v1")...)
	}
	revision := fmt.Sprintf("%x", sha256.Sum256(fingerprint))
	final := filepath.Join(c.Root, revision)
	renderRoot := final
	if c.Mounted && c.Engine != "openclaw" {
		renderRoot = c.AgentDir()
	}
	env, err := c.render(stage, renderRoot, text, servers, model, vision)
	if err != nil {
		return empty, err
	}
	if err = writeJSON(filepath.Join(stage, "manifest.json"), map[string]string{"revision": revision, "version": c.Version, "agent_code": c.Agent, "engine": c.Engine}); err != nil {
		return empty, err
	}
	if err = ctx.Err(); err != nil {
		return empty, err
	}
	if _, err = os.Lstat(final); os.IsNotExist(err) {
		err = os.Rename(stage, final)
	} else if err == nil {
		err = verify(stage, final, c.Engine)
	}
	if err != nil {
		return empty, err
	}
	digest, err := managedDigest(final, c.Engine)
	if err != nil {
		return empty, err
	}
	if err = c.publish(revision); err != nil {
		return empty, err
	}
	targets := new(atomic.Value)
	targets.Store(data.traceTargets)
	return Snapshot{subject: data.subject, targets: targets, framework: framework, skillKey: skillKey, route: route, SupportVision: supportsVision(data), requestRevision: requestRevision, Revision: revision, Path: final, Environment: env, grants: data.grants, files: digest, version: c.Version, identity: c.Identity()}, nil
}
