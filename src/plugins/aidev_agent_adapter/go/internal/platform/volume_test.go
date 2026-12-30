package platform

import (
	"context"
	"crypto/md5"
	"encoding/base64"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

func skillVolume(t *testing.T) string {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	must(t, err)
	must(t, os.MkdirAll(filepath.Join(root, "skills/demo/bin"), 0700))
	must(t, os.Mkdir(filepath.Join(root, ".skill-versions"), 0700))
	must(t, os.WriteFile(filepath.Join(root, ".skill-versions/demo"), []byte("v1\n"), 0600))
	must(t, os.WriteFile(filepath.Join(root, "skills/demo/SKILL.md"), []byte("volume"), 0600))
	must(t, os.WriteFile(filepath.Join(root, "skills/demo/bin/run"), []byte("script"), 0700))
	return root
}

func TestAgentInfoVolumeAndPinnedFallback(t *testing.T) {
	root := skillVolume(t)
	var requests int32
	data := archive(t, "SKILL.md")
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/skill/42/") {
			atomic.AddInt32(&requests, 1)
			if r.URL.Query().Get("version") != "v2" {
				t.Error("wrong pin")
			}
			respond(w, object{"id": 42, "version": "v2", "skill_code": "demo", "file_md5": fmt.Sprintf("%x", md5.Sum(data)), "archive_base64": base64.StdEncoding.EncodeToString(data)})
			return
		}
		d := basic()
		d["skills"] = []object{{"id": 42, "skill_code": "demo", "version": "stale-metadata"}}
		respond(w, d)
	})
	cl.c.Source = "agent_info"
	cl.volume = root
	first, err := cl.Sync(context.Background())
	must(t, err)
	file := filepath.Join(first.Path, "skills/demo/bin/run")
	st, err := os.Stat(file)
	must(t, err)
	if st.Mode().Perm() != 0700 || atomic.LoadInt32(&requests) != 0 {
		t.Fatal("did not use volume")
	}
	must(t, os.WriteFile(filepath.Join(root, "skills/demo/bin/run"), []byte("different"), 0700))
	second, err := cl.Sync(context.Background())
	must(t, err)
	content, err := os.ReadFile(file)
	must(t, err)
	if string(content) != "script" || second.Revision == first.Revision {
		t.Fatal("mutable snapshot")
	}
	cl.c.Pins = map[int64]string{42: "v2"}
	third, err := cl.Sync(context.Background())
	must(t, err)
	b, err := os.ReadFile(filepath.Join(third.Path, "skills/demo/SKILL.md"))
	must(t, err)
	if string(b) != "content" || atomic.LoadInt32(&requests) != 1 {
		t.Fatal("missing pinned fallback")
	}
}

func TestVolumeRejectsLinkedPaths(t *testing.T) {
	for _, path := range []string{"skills", "skills/demo", "skills/demo/SKILL.md", "skills/demo/bin/run", ".skill-versions", ".skill-versions/demo"} {
		t.Run(path, func(t *testing.T) {
			root := skillVolume(t)
			target := filepath.Join(root, path)
			must(t, os.Rename(target, target+".real"))
			must(t, os.Symlink(target+".real", target))
			if _, _, err := volumeSkill(context.Background(), root, filepath.Join(t.TempDir(), "copy"), "demo", "v1"); err == nil {
				t.Fatal("accepted link")
			}
		})
	}
}

func TestVolumeCancellationAndUnpinnedVersion(t *testing.T) {
	root := skillVolume(t)
	dst := filepath.Join(t.TempDir(), "copy")
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, _, err := volumeSkill(ctx, root, dst, "demo", "v2"); !errors.Is(err, context.Canceled) {
		t.Fatal("ignored cancellation")
	}
	version, found, err := volumeSkill(context.Background(), root, dst, "demo", "")
	must(t, err)
	if !found || version != "v1" {
		t.Fatal("lost resolved version")
	}
}
