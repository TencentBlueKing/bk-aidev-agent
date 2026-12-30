package platform

import (
	"aidev/adapter/internal/telemetry"
	"encoding/json"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
)

func TestBuiltinDiscoveryDiagnostics(t *testing.T) {
	for _, mode := range []string{"denied", "recovered", "degraded", "invalid", "unknown", "timeout"} {
		t.Run(mode, func(t *testing.T) {
			t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
			t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
			start := telemetry.NewGeneration("00-"+strings.Repeat("1", 32)+"-"+strings.Repeat("2", 16)+"-01", "vendor=state", "opencode", "reload", 2)
			start.Sync()
			var calls int32
			carriers := make(chan string, 2)
			s := runtimeSnapshot(t, withKnowledge(), func(w http.ResponseWriter, r *http.Request) {
				carriers <- r.Header.Get("Traceparent")
				if r.Header.Get("Tracestate") != "vendor=state" {
					t.Error("missing tracestate")
				}
				if atomic.AddInt32(&calls, 1) > 1 {
					respond(w, object{"tools": []object{}})
					return
				}
				w.Header().Set("X-Bkapi-Request-Id", "rid_42")
				switch mode {
				case "degraded":
					http.Error(w, "private", 503)
				case "timeout":
					http.Error(w, `{"error":{"code":"REQUEST_TIMEOUT"}}`, 400)
				case "invalid":
					respond(w, object{"tools": "private"})
				case "unknown":
					w.Header().Set("X-Bkapi-Request-Id", "/private")
					http.Error(w, `{"code":"private"}`, 400)
				default:
					http.Error(w, `{"code":409,"error":{"code":"IAM_NO_PERMISSION","message":"private"}}`, 409)
				}
			})
			s.BindDiscovery(start.Discovery())
			_, at := serveTools(t, s, builtinName)
			sid, _ := sendRPC(t, at, "", rpcInit, 200)
			_, body := sendRPC(t, at, sid, rpcList, 200)
			if strings.Contains(body, "private") || strings.Contains(body, "knowledge_retrieval") != (mode == "degraded") {
				t.Fatal("unexpected discovery result")
			}
			if mode == "recovered" {
				sendRPC(t, at, sid, rpcList, 200)
			}
			rows := start.FinishReload()
			if len(rows) != 2+int(atomic.LoadInt32(&calls)) {
				t.Fatal("missing spans", len(rows))
			}
			raw, _ := json.Marshal(rows)
			if strings.Contains(string(raw), "private") {
				t.Fatal("unfiltered diagnostics")
			}
			root := rows[len(rows)-1]
			for _, row := range rows[:len(rows)-2] {
				if row["name"] != "adapter.mcp.discover" || row["kind"] != "CLIENT" || row["parent_span_id"] != root["span_id"] || <-carriers != "00-"+row["trace_id"].(string)+"-"+row["span_id"].(string)+"-01" {
					t.Fatal("discovery chain")
				}
			}
			attrs := rows[0]["attributes"].(object)
			reason := "mcp_discover_" + map[string]string{"denied": "auth_failed", "recovered": "auth_failed", "timeout": "timeout", "degraded": "unavailable", "unknown": "rejected", "invalid": "invalid_response"}[mode]
			if attrs["aidev.reason"] != reason || attrs["url.path"] != discoveryPath || attrs["http.request.method"] != "POST" {
				t.Fatal("classification")
			}
			if mode == "denied" && (attrs["http.response.status_code"] != 409 || attrs["aidev.api.error_code"] != "IAM_NO_PERMISSION" || attrs["bk.apigw.request_id"] != "rid_42") {
				t.Fatal("lost gateway metadata")
			}
			if (rows[0]["status"] == "OK") != (mode == "degraded") {
				t.Fatal("wrong outcome")
			}
			if mode == "recovered" || mode == "degraded" {
				reason = "failed"
			}
			if root["status_message"] != reason {
				t.Fatal("stale reason")
			}
		})
	}
}

func TestBuiltinDiscoveryRuntimeParent(t *testing.T) {
	start := telemetry.NewGeneration("", "", "opencode", "startup", 1)
	start.Sync()
	carriers := make(chan string, 2)
	s := runtimeSnapshot(t, basic(), func(w http.ResponseWriter, r *http.Request) {
		carriers <- r.Header.Get("Traceparent")
		http.Error(w, "private", 404)
	})
	s.BindDiscovery(start.Discovery())
	p, at := serveTools(t, s, builtinName)
	sid, _ := sendRPC(t, at, "", rpcInit, 200)
	start.Connect()
	sendRPC(t, at, sid, rpcList, 200)
	if <-carriers != "" {
		t.Fatal("stale startup carrier")
	}
	const parent = "00-11111111111111111111111111111111-2222222222222222-01"
	p.BindTrace("turn", parent)
	out := make(chan []object, 1)
	p.ObserveModels(func(rows []object) { out <- rows })
	sendRPC(t, at, sid, rpcList, 200)
	select {
	case rows := <-out:
		row := rows[0]
		if row["parent_span_id"] != parent[36:52] || row["trace_id"] != parent[3:35] || row["status_message"] != "mcp_discover_route_not_found" || <-carriers != parent[:36]+row["span_id"].(string)+"-01" {
			t.Fatal("runtime discovery chain")
		}
	default:
		t.Fatal("missing turn discovery")
	}
	start.Finish(false, func(rows []object) {
		if len(rows) != 3 || rows[2]["status_message"] != "failed" {
			t.Fatal("runtime failure leaked to startup")
		}
	})
}
