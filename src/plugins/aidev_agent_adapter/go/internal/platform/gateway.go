package platform

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"sync/atomic"
	"time"
)

// A generation owns its model selection. Only its credential can change while
// requests are running. No route or credential is serialized in the manifest.
type modelRoute struct {
	config                            Config
	mcp                               map[string]destination
	builtin                           *binding
	platformTransport                 http.RoundTripper
	secret                            string
	endpoint, model, fallback, vision string
	temperature, maxTokens            any
	token                             atomic.Value
	transport                         http.RoundTripper
}

func (cl *Client) modelRoute(data info, model string) (*modelRoute, error) {
	c := cl.c
	r := &modelRoute{config: c, model: model}
	for _, source := range []object{data.Model, data.PromptSetting} {
		name, _ := source["fallback_vision_model"].(string)
		if name = strings.TrimSpace(name); name != "" {
			r.vision = name
			break
		}
	}
	if model == "" && r.vision == "" {
		return nil, nil
	}
	if model != "" {
		if f := data.Model["fallback_model"]; f != nil {
			if _, ok := f.(string); !ok {
				return nil, invalid
			}
		}
		r.fallback, _ = data.Model["fallback_model"].(string)
		r.temperature = data.Model["temperature"]
		r.maxTokens = data.Model["max_tokens"]
		if r.temperature != nil {
			n, ok := r.temperature.(json.Number)
			v, e := n.Float64()
			if !ok || e != nil || v < 0 || v > 2 {
				return nil, invalid
			}
		}
		if r.maxTokens != nil {
			n, ok := r.maxTokens.(json.Number)
			v, e := n.Int64()
			if !ok || e != nil || v <= 0 {
				return nil, invalid
			}
		}
	}
	native, _ := c.Native["model"].(object)
	raw, _ := native["base_url"].(string)
	if c.Provider != "" {
		models, _ := c.Native["models"].(object)
		providers, _ := models["providers"].(object)
		provider, _ := providers[c.Provider].(object)
		if v, ok := provider["baseUrl"].(string); ok {
			raw = v
		}
	}
	u, err := remote(raw)
	if err == nil && u.Scheme == "https" && u.RawQuery == "" && !u.ForceQuery && !strings.Contains(raw, "#") {
		r.endpoint = strings.TrimRight(raw, "/")
	} else if model != "" && c.Supported() {
		return nil, invalid
	}
	r.token.Store(cl.token)
	return r, nil
}

func (s Snapshot) UpdateToken(token string) {
	if s.route != nil && s.route.token.Load() != token {
		s.route.token.Store(token)

	}
}
func (s Snapshot) HasVisionFallback() bool { return s.route != nil && s.route.vision != "" }

func (r *modelRoute) client(timeout time.Duration) *http.Client {
	transport := r.transport
	if transport == nil {
		transport = remoteTransport()
	}
	return &http.Client{Transport: transport, Timeout: timeout, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

func (r *modelRoute) request(ctx context.Context, client *http.Client, model string, body object) (*http.Response, error) {
	if r.endpoint == "" {
		return nil, invalid
	}
	token, _ := r.token.Load().(string)
	if token == "" {
		return nil, invalid
	}
	method, target := http.MethodGet, r.endpoint+"/models"
	var data []byte
	if body != nil {
		method, target = http.MethodPost, r.endpoint+"/chat/completions"
		body["model"] = model
		var err error
		data, err = json.Marshal(body)
		if err != nil {
			return nil, invalid
		}
	}
	req, err := http.NewRequestWithContext(ctx, method, target, bytes.NewReader(data))
	if err != nil {
		return nil, invalid
	}
	auth, _ := json.Marshal(map[string]string{"bk_app_code": r.config.App, "access_token": token})
	injectParent(req)
	req.Header.Set("X-Bkapi-Authorization", string(auth))
	req.Header.Set("X-Bk-Tenant-Id", r.config.Tenant)
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Accept-Encoding", "identity")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("X-Model-Name", model)
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode/100 == 3 {
		resp.Body.Close()
		return nil, invalid
	}
	return resp, nil
}
