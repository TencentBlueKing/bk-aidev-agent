package platform

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/protocol"
	"aidev/adapter/internal/telemetry"
)

var ErrAccessRevoked = errors.New("platform access revoked")
var invalid = errors.New("invalid platform configuration")

type Client struct {
	volume        string
	c             Config
	http          *http.Client
	auth          string
	token, secret string
}

func New(c Config, token, secret string) *Client {
	credentials := map[string]string{"bk_app_code": c.App, "access_token": token}
	if secret != "" {
		credentials["bk_app_secret"] = secret
	}
	auth, _ := json.Marshal(credentials)
	tr := &http.Transport{ForceAttemptHTTP2: true, IdleConnTimeout: 90 * time.Second}
	return &Client{volume: "/app/.storage/agent", c: c, token: token, secret: secret, auth: string(auth), http: &http.Client{Timeout: 30 * time.Second, Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
}
func (cl *Client) GatewayHeaders() http.Header {
	headers := make(http.Header)
	headers.Set("X-Bkapi-Authorization", cl.auth)
	headers.Set("X-Bk-Tenant-Id", cl.c.Tenant)
	return headers
}

func (cl *Client) Close() { cl.http.CloseIdleConnections() }

func (cl *Client) request(ctx context.Context, path string, query url.Values, result any, retry bool) error {
	u, err := url.Parse(cl.c.Endpoint)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" {
		return invalid
	}
	target := strings.TrimRight(cl.c.Endpoint, "/") + path + "?" + query.Encode()
	for attempt := 0; ; attempt++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
		if err != nil {
			return invalid
		}
		req.Header = cl.GatewayHeaders()
		telemetry.InjectAgentInfo(req)
		resp, err := cl.http.Do(req)
		if err != nil {
			return telemetry.Failure(ctx, "api_unavailable", err)
		}
		telemetry.AgentResponse(ctx, resp.StatusCode, resp.Header)
		if resp.StatusCode == 401 || resp.StatusCode == 403 {
			resp.Body.Close()
			return telemetry.Failure(ctx, fmt.Sprintf("api_http_%d", resp.StatusCode), ErrAccessRevoked)
		}
		var body struct {
			Error  json.RawMessage `json:"error"`
			Result *bool           `json:"result"`
			Code   json.RawMessage `json:"code"`
			Data   json.RawMessage `json:"data"`
		}
		decoder := json.NewDecoder(resp.Body)
		err = decoder.Decode(&body)
		if err == nil && decoder.Decode(new(any)) != io.EOF {
			err = invalid
		}
		resp.Body.Close()
		code := string(body.Code)
		var nested struct {
			Code string `json:"code"`
		}
		_ = json.Unmarshal(body.Error, &nested)
		for _, candidate := range []string{strings.Trim(code, "\""), nested.Code} {
			switch candidate {
			case "UNAUTHENTICATED", "IAM_NO_PERMISSION", "NO_PERMISSION":
				return telemetry.Failure(ctx, "access_denied", ErrAccessRevoked)
			}
		}
		retryCode := nested.Code
		if retryCode == "" && code != "null" {
			retryCode = strings.Trim(code, "\"")
		}
		if retry && resp.StatusCode == 409 && attempt < 3 && (retryCode == "" || retryCode == "ABORTED") {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(time.Second << attempt):
				continue
			}
		}
		if resp.StatusCode/100 != 2 {
			return telemetry.Failure(ctx, fmt.Sprintf("api_http_%d", resp.StatusCode), invalid)
		}
		if err != nil {
			return telemetry.Failure(ctx, "invalid_envelope", invalid)
		}
		if (body.Result != nil && !*body.Result) || (code != "" && code != "0" && code != `"0"` && code != `"success"`) {
			return telemetry.Failure(ctx, "api_rejected", invalid)
		}
		if len(body.Data) == 0 || body.Data[0] != '{' {
			return telemetry.Failure(ctx, "invalid_envelope", invalid)
		}
		d := json.NewDecoder(bytes.NewReader(body.Data))
		d.UseNumber()
		return d.Decode(result)
	}
}

type info struct {
	subject       AgentIdentity
	traceTargets  []telemetry.Target
	grants        authorization
	Allowed       bool            `json:"allowed_access"`
	Code          string          `json:"code"`
	App           string          `json:"app_code"`
	Generation    json.RawMessage `json:"config_generation"`
	Prompt        map[string]any  `json:"prompt"`
	Framework     *string         `json:"framework_system_prompt"`
	Servers       []server        `json:"mcps"`
	Skills        []skill         `json:"skills"`
	Resources     []object        `json:"resources"`
	Knowledge     object          `json:"knowledgebases"`
	builtin       *binding
	Runtime       bool           `json:"runtime_mcp"`
	Model         map[string]any `json:"model"`
	PromptSetting map[string]any `json:"prompt_setting"`
}

func (cl *Client) fetch(ctx context.Context, rollback bool) (info, error) {
	return cl.fetchInfo(ctx, rollback, !rollback)
}
func (cl *Client) fetchInfo(ctx context.Context, rollback, retry bool) (info, error) {
	var data info
	c := cl.c
	if c.App == "." || c.App == ".." {
		return data, invalid
	}
	var raw json.RawMessage
	err := telemetry.AgentInfo(ctx, func(ctx context.Context) error {
		return cl.request(ctx, "/openapi/aidev/agents/v1/agents/"+url.PathEscape(c.App)+"/", url.Values{"version": {c.Version}}, &raw, c.Version == "draft" && retry)
	})
	if err != nil {
		return data, err
	}
	var fields object
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	if err = d.Decode(&fields); err != nil {
		return data, invalid
	}
	if fields["allowed_access"] != true {
		return data, telemetry.Failure(ctx, "access_denied", ErrAccessRevoked)
	}
	if fields["app_code"] != c.App || (fields["code"] != c.Agent && fields["code"] != c.App) {
		return data, telemetry.Failure(ctx, "identity_mismatch", invalid)
	}
	if c.Generation > 0 && (c.Version == "draft" || c.Revision == protocol.PublishedRevision(c.Version, c.Generation)) {
		n, ok := fields["config_generation"].(json.Number)
		observed, err := n.Int64()
		if !ok || err != nil || observed < c.Generation || observed != c.Generation && (!rollback || c.Version != "draft") {
			return data, invalid
		}
	}
	if fields["runtime_mcp"] == true {
		if raw, exists := fields["resources"]; exists {
			if _, ok := raw.([]any); !ok {
				return data, invalid
			}
		}
	}
	if !rollback {
		d = json.NewDecoder(bytes.NewReader(raw))
		d.UseNumber()
		if err = d.Decode(&data); err != nil {
			return data, invalid
		}
	}
	encoded, _ := fields["otel_info"].(string)
	data.subject = subject(fields)
	data.traceTargets = telemetry.PlatformTargets(encoded)
	data.grants, err = grants(fields, c.Version == "draft")
	if err != nil {
		return data, err
	}
	return data, nil
}

func prompt(p map[string]any) (string, error) {
	switch v := p["collection_content"].(type) {
	case nil:
	case string:
		return v, nil
	case []any:
		if len(v) > 0 {
			var parts []string
			for _, m := range v {
				msg, _ := m.(map[string]any)
				text, ok := msg["content"].(string)
				if !ok || (msg["role"] != "system" && msg["role"] != "developer") {
					return "", invalid
				}
				parts = append(parts, text)
			}
			return strings.Join(parts, "\n\n"), nil
		}
	default:
		return "", invalid
	}
	s, ok := p["content"].(string)
	if !ok {
		return "", invalid
	}
	return s, nil
}

func (cl *Client) Run(ctx context.Context, watch bool, out, stderr io.Writer) error {
	if watch && time.Duration(cl.c.Poll*float64(time.Second)) <= 0 {
		return invalid
	}
	for {
		snapshot, err := cl.Sync(ctx)
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if err != nil {
			if !watch || errors.Is(err, isolation.ErrMigration) {
				return err
			}
			if _, err = fmt.Fprintln(stderr, "Configuration sync failed; previous snapshot retained"); err != nil {
				return err
			}
		} else if err = json.NewEncoder(out).Encode(snapshot); err != nil {
			return err
		}
		if !watch {
			return nil
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Duration(cl.c.Poll * float64(time.Second))):
		}
	}
}
