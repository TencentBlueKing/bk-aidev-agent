package platform

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"

	"aidev/adapter/internal/telemetry"
)

func TestStartupPlatformFailureCodes(t *testing.T) {
	for _, tc := range []struct {
		status       int
		body, reason string
		cause        error
		infoOK       bool
	}{
		{404, "private", "api_http_404", invalid, false},
		{403, "private", "api_http_403", ErrAccessRevoked, false},
		{200, "private", "invalid_envelope", invalid, false},
		{200, `{"result":false,"message":"private"}`, "api_rejected", invalid, false},
		{200, `{"data":{"allowed_access":false}}`, "access_denied", ErrAccessRevoked, true},
		{200, `{"data":{"allowed_access":true,"app_code":"private"}}`, "identity_mismatch", invalid, true},
		{200, `{"data":{"allowed_access":true,"app_code":"app","code":"biz","config_generation":7,"prompt":{"collection_content":[{"role":"user","content":"private"}]}}}`, "invalid_prompt", invalid, true},
	} {
		t.Run(tc.reason, func(t *testing.T) {
			cl := fixture(t, func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("X-Bkapi-Request-Id", "req_123")
				w.Header().Set("X-Request-Id", "private")
				w.WriteHeader(tc.status)
				io.WriteString(w, tc.body)
			})
			s := telemetry.NewGeneration("", "", "pi", "startup", 7)
			s.Sync()
			_, err := cl.Sync(s.Context(context.Background()))
			if err != tc.cause {
				t.Fatal("changed error identity")
			}
			var batch []map[string]any
			s.Finish(false, func(rows []map[string]any) { batch = rows })
			b, _ := json.Marshal(batch)
			if len(batch) != 3 || strings.Contains(string(b), "private") {
				t.Fatal("unexpected diagnostics")
			}
			for _, span := range batch {
				attrs := span["attributes"].(map[string]any)
				if span["name"] == "agent.info" {
					if attrs["http.response.status_code"] != tc.status || attrs["bk.apigw.request_id"] != "req_123" || attrs["http.request.method"] != "GET" {
						t.Fatal("request metadata")
					}
					if tc.infoOK {
						if span["status"] != "OK" || attrs["aidev.reason"] != nil {
							t.Fatal("post-fetch error attributed to HTTP")
						}
						continue
					}
				}
				if span["status_message"] != tc.reason || attrs["aidev.reason"] != tc.reason || span["status"] != "ERROR" {
					t.Fatal("missing diagnostic")
				}
			}
		})
	}
}
