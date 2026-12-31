package platform

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

// Grant digests stay in memory and are never included in the snapshot manifest.
type authorization map[[32]byte]struct{}

func grants(data object, draft bool) (authorization, error) {
	result := authorization{}
	add := func(kind string, value any) {
		raw, _ := json.Marshal([]any{kind, value})
		result[sha256.Sum256(raw)] = struct{}{}
	}
	if !draft {
		for _, k := range []string{"code", "app_code", "allowed_access", "user_scope", "approval_settings", "runtime_mcp", "resources", "mcps", "skills", "subagents", "knowledgebases", "model"} {
			add(k, data[k])
		}
		return result, nil
	}
	add("identity", []any{data["code"], data["app_code"], data["id"]})
	add("approval", data["approval_settings"])
	add("scope", data["user_scope"])
	if data["user_scope"] == "public" {
		add("scope", "custom")
	}
	if data["runtime_mcp"] == true {
		add("runtime_mcp", true)
	}
	knowledge, ok := data["knowledgebases"].(object)
	if !ok && data["knowledgebases"] != nil {
		return nil, invalid
	}
	for _, k := range []string{"resources", "skills", "subagents", "knowledge", "mcps"} {
		raw := data[k]
		if k == "knowledge" {
			raw = knowledge["items"]
		}
		list, ok := raw.([]any)
		if !ok && raw != nil {
			return nil, invalid
		}
		for _, v := range list {
			switch k {
			case "knowledge":
				add(k, []any{v, knowledge["scalar"], knowledge["scalar_expression"]})
			case "mcps":
				item, ok := v.(object)
				if !ok {
					return nil, invalid
				}
				url, _ := item["url"].(string)
				if item["status"] != "ready" || url == "" {
					continue
				}
				endpoint := []any{item["id"], item["mcp_code"], url, item["transport"], item["credential_type"]}
				add("mcp", endpoint)
				if item["is_selected_all"] == false {
					tools, ok := item["selected_tools"].([]any)
					if !ok && item["selected_tools"] != nil {
						return nil, invalid
					}
					for _, tool := range tools {
						add("mcp_tool", []any{endpoint, tool})
					}
				} else {
					add("mcp_all", endpoint)
				}
			default:
				add(k, v)
			}
		}
	}
	return result, nil
}

func managedDigest(dir, engine string) ([32]byte, error) {
	h := sha256.New()
	err := filepath.WalkDir(dir, func(p string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(dir, p)
		if err != nil {
			return err
		}
		if !managed(rel, engine) {
			if entry.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		stat, err := os.Lstat(p)
		if err != nil {
			return err
		}
		fmt.Fprintf(h, "%d:%s:%o:", len(rel), rel, stat.Mode())
		if stat.IsDir() {
			return nil
		}
		if !stat.Mode().IsRegular() || stat.Sys().(*syscall.Stat_t).Nlink != 1 {
			return invalid
		}
		f, err := os.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
		if err != nil {
			return err
		}
		defer f.Close()
		fmt.Fprintf(h, "%d:", stat.Size())
		_, err = io.Copy(h, f)
		return err
	})
	var digest [32]byte
	copy(digest[:], h.Sum(nil))
	return digest, err
}

func managed(rel, engine string) bool {
	return !strings.HasPrefix(rel, "workspace/") || engine == "openclaw" && (rel == "workspace/SOUL.md" || rel == "workspace/skills" || strings.HasPrefix(rel, "workspace/skills/"))
}

func activate(root, revision string) error {
	tmp, err := os.MkdirTemp(root, ".activate-")
	if err != nil {
		return err
	}
	defer os.Remove(tmp)
	next := filepath.Join(tmp, "next")
	if err = os.Symlink(revision, next); err != nil {
		return err
	}
	defer os.Remove(next)
	return os.Rename(next, filepath.Join(root, "current"))
}

// Restore checks the old grants with the newest credentials. The draft may
// advance, but neither its prompt nor its mutable skill sources are re-rendered.
func (cl *Client) Restore(ctx context.Context, s Snapshot) error {
	c := cl.c
	if len(s.grants) == 0 || s.identity != c.Identity() || s.version != c.Version || s.Path != filepath.Join(c.Root, s.Revision) {
		return invalid
	}
	lock, err := lockRoot(c.Root, s.identity)
	if err != nil {
		return err
	}
	defer lock.Close()
	data, err := cl.fetch(ctx, true)
	if err != nil {
		return err
	}
	for key := range s.grants {
		if _, ok := data.grants[key]; !ok {
			return ErrAccessRevoked
		}
	}
	digest, err := managedDigest(s.Path, c.Engine)
	if err != nil || digest != s.files {
		return invalid
	}
	if err = ctx.Err(); err != nil {
		return err
	}
	if err = c.publish(s.Revision); err != nil {
		return err
	}
	if s.targets != nil {
		s.targets.Store(data.traceTargets)
	}
	return nil
}
