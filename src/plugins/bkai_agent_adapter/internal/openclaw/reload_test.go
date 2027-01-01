package openclaw

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func TestReloadRequiresAppliedRevision(t *testing.T) {
	for _, scenario := range []string{"pending", "unchanged", "invalid-prior", "publish-error", "gateway-exit", "invalid-skills", "wrong-workspace"} {
		t.Run(scenario, func(t *testing.T) {
			t.Setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", "3")
			stopped := make(chan struct{})
			complete := make(chan struct{})
			addr := peer(t, func(ws *websocket.Conn) {
				defer close(complete)
				event(ws, "connect.challenge", object{"nonce": "test"})
				respond(ws, receive(t, ws, "connect"), object{})
				revision := func(rev, active string) {
					respond(ws, receive(t, ws, "config.get"), object{"valid": true, "configRevisionHash": rev, "appliedConfigHash": active})
				}
				if scenario == "invalid-prior" {
					revision("pending", "old")
					return
				}
				revision("old", "old")
				if scenario == "publish-error" {
					return
				}
				if scenario != "unchanged" {
					revision("new", "old")
					if scenario == "gateway-exit" {
						close(stopped)
						return
					}
					revision("old", "old")
					revision("new", "new")
				}
				req := receive(t, ws, "skills.status")
				if req["params"].(object)["refresh"] != true {
					t.Error("missing refresh")
				}
				result := object{"workspaceDir": "workspace", "skills": []any{}}
				if scenario == "invalid-skills" {
					result["skills"] = nil
				}
				if scenario == "wrong-workspace" {
					result["workspaceDir"] = "elsewhere"
				}
				respond(ws, req, result)
			})
			p := Process{address: addr, token: "fixture", done: stopped}
			calls := 0
			sentinel := errors.New("publish failure")
			err := p.Reload(context.Background(), func() (bool, error) {
				calls++
				if scenario == "publish-error" {
					return false, sentinel
				}
				return scenario != "unchanged", nil
			}, "workspace", true)
			select {
			case <-complete:
			case <-time.After(5 * time.Second):
				t.Fatal("unclosed control connection")
			}
			success := scenario == "pending" || scenario == "unchanged"
			if (err == nil) != success || scenario == "publish-error" && !errors.Is(err, sentinel) {
				t.Fatalf("unexpected result %v", err)
			}
			if scenario == "invalid-prior" && calls != 0 || scenario != "invalid-prior" && calls != 1 {
				t.Fatal("publication count", calls)
			}
		})
	}
}
