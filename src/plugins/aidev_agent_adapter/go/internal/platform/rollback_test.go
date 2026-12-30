package platform

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"

	"aidev/adapter/internal/protocol"
)

func TestDraftRestoreRechecksGrantsAndKeepsOldFiles(t *testing.T) {
	var phase int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		d := basic()
		d["user_scope"] = "custom"
		d["resources"] = []object{{"id": 1}}
		mode := atomic.LoadInt32(&phase)
		if mode > 0 {
			d["config_generation"] = 8
			d["prompt"] = object{"content": "changed"}
			d["user_scope"] = "public"
			d["resources"] = []object{{"id": 1}, {"id": 2}}
		}
		if mode == 2 {
			d["resources"] = []object{{"id": 2}}
		}
		if mode == 3 {
			d["config_generation"] = 6
		}
		if mode == 4 {
			d["allowed_access"] = false
		}
		respond(w, d)
	})
	ctx := context.Background()
	old, err := cl.Sync(ctx)
	must(t, err)
	atomic.StoreInt32(&phase, 1)
	cl.c.Generation = 8
	next, err := cl.Sync(ctx)
	must(t, err)
	if next.Revision == old.Revision {
		t.Fatal("expected a different snapshot")
	}
	cl.c.Generation = 7
	for _, mode := range []int32{2, 3, 4} {
		atomic.StoreInt32(&phase, mode)
		if err = cl.Restore(ctx, old); err == nil {
			t.Fatal("unsafe restore", mode)
		}
		target, err := os.Readlink(filepath.Join(cl.c.Root, "current"))
		must(t, err)
		if target != next.Revision {
			t.Fatal("switched before authorization")
		}
	}
	atomic.StoreInt32(&phase, 1)
	must(t, cl.Restore(ctx, old))
	text, err := os.ReadFile(filepath.Join(cl.c.Root, "current", "AGENTS.md"))
	must(t, err)
	if string(text) != "A\n\nB" {
		t.Fatal("draft re-rendered")
	}
	must(t, os.WriteFile(filepath.Join(old.Path, "AGENTS.md"), []byte("tampered"), 0600))
	if cl.Restore(ctx, old) == nil {
		t.Fatal("modified snapshot accepted")
	}
}

func TestPublishedRestoreRequiresExactAuthorization(t *testing.T) {
	var changed int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		d := basic()
		d["model"] = object{"llm_code": "bound"}
		if atomic.LoadInt32(&changed) == 1 {
			d["model"] = object{"llm_code": "replacement"}
		}
		respond(w, d)
	})
	cl.c.Version = "v1"
	cl.c.Revision = protocol.PublishedRevision("v1", 7)
	ctx := context.Background()
	old, err := cl.Sync(ctx)
	must(t, err)
	must(t, cl.Restore(ctx, old))
	atomic.StoreInt32(&changed, 1)
	if !errors.Is(cl.Restore(ctx, old), ErrAccessRevoked) {
		t.Fatal("model change accepted")
	}
}

func TestPermissionErrorsPreventFallback(t *testing.T) {
	for _, mode := range []string{"401", "403", "IAM_NO_PERMISSION", "NO_PERMISSION", "UNAUTHENTICATED"} {
		t.Run(mode, func(t *testing.T) {
			cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
				switch mode {
				case "401":
					w.WriteHeader(401)
				case "403":
					w.WriteHeader(403)
				default:
					json.NewEncoder(w).Encode(object{"result": false, "error": object{"code": mode}})
				}
			})
			if _, err := cl.Sync(context.Background()); !errors.Is(err, ErrAccessRevoked) {
				t.Fatal("unclassified permission denial")
			}
		})
	}
}

func TestDraftGrantBoundaries(t *testing.T) {
	for _, field := range []string{"identity", "approval", "scope", "runtime", "knowledge", "mcp_url", "tool", "all"} {
		t.Run(field, func(t *testing.T) {
			mcp := object{"mcp_code": "docs", "status": "ready", "url": "https://example.org", "is_selected_all": field == "all", "selected_tools": []any{object{"tool_name": "read"}}}
			kb := object{"items": []any{object{"id": 9}}, "scalar": "one"}
			d := object{"id": 1, "user_scope": "public", "runtime_mcp": true, "knowledgebases": kb, "mcps": []any{mcp}}
			before, err := grants(d, true)
			must(t, err)
			switch field {
			case "identity":
				d["id"] = 2
			case "approval":
				d["approval_settings"] = true
			case "scope":
				d["user_scope"] = "custom"
			case "runtime":
				d["runtime_mcp"] = false
			case "knowledge":
				kb["scalar"] = "two"
			case "mcp_url":
				mcp["url"] = "https://example.org/other"
			case "tool":
				mcp["selected_tools"] = []any{}
			case "all":
				mcp["is_selected_all"] = false
			}
			after, err := grants(d, true)
			must(t, err)
			for k := range before {
				if _, ok := after[k]; !ok {
					return
				}
			}
			t.Fatal("lost grant not detected")
		})
	}
}
