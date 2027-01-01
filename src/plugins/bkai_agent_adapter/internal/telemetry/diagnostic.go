package telemetry

import (
	"context"
	"net/http"
	"regexp"
)

// Keep arbitrary upstream messages, URLs and response bodies out of both
// startup progress and OTLP. The underlying error retains its identity.
var reasonCode = regexp.MustCompile("^(api_http_[1-5][0-9]{2}|api_rejected|api_unavailable|invalid_envelope|identity_mismatch|access_denied|invalid_prompt|invalid_mcp|invalid_skill|model_missing|registration_rejected|TimeoutError|model_(http|transport|stream|truncated)|mcp_discover_(rejected|route_not_found|auth_failed|timeout|unavailable|invalid_response)|failed)$")
var requestID = regexp.MustCompile("^[A-Za-z0-9_-]{1,64}$")

func Failure(ctx context.Context, reason string, err error) error {
	s, _ := ctx.Value(startupKey{}).(*Startup)
	if err != nil && s != nil && !s.finished && s.reason == "" && reasonCode.MatchString(reason) {
		s.reason = reason
	}
	return err
}
func (s *Startup) failureReason() string {
	if s.reason == "" {
		return "failed"
	}
	return s.reason
}
func (s *Startup) RegistrationRejected() {
	if s != nil && !s.finished && s.stage == "runner.connect" {
		s.reason = "registration_rejected"
	}
}

// Only collect the final agent.info attempt, never a subsequent download.
func AgentResponse(ctx context.Context, status int, h http.Header) {
	carrier, ok := ctx.Value(agentInfoKey{}).(infoCarrier)
	if !ok {
		return
	}
	carrier.attrs["http.response.status_code"] = status
	delete(carrier.attrs, "bk.apigw.request_id")
	id := h.Get("X-Bkapi-Request-Id")
	if id == "" {
		id = h.Get("X-Request-Id")
	}
	if requestID.MatchString(id) {
		carrier.attrs["bk.apigw.request_id"] = id
	}
}
