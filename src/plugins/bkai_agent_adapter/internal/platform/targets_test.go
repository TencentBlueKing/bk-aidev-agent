package platform

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
)

func TestSnapshotTargetsReauthorized(t *testing.T) {
	var phase int32
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		data := basic()
		if atomic.LoadInt32(&phase) == 0 {
			data["otel_info"] = base64.StdEncoding.EncodeToString([]byte(`{"otel_url":"https://collector","otel_token":"private-test","protocol":"http"}`))
		}
		respond(w, data)
	})
	ctx := context.Background()
	s, err := cl.Sync(ctx)
	must(t, err)
	raw, err := json.Marshal(s)
	must(t, err)
	if len(s.TraceTargets()) != 1 || strings.Contains(string(raw), "private-test") {
		t.Fatal("missing or exposed target")
	}
	atomic.StoreInt32(&phase, 1)
	next, err := cl.Sync(ctx)
	must(t, err)
	if len(next.TraceTargets()) != 0 || next.Revision != s.Revision {
		t.Fatal("target changed engine snapshot")
	}
	must(t, cl.Restore(ctx, s))
	if len(s.TraceTargets()) != 0 {
		t.Fatal("obsolete target after restore")
	}
}
