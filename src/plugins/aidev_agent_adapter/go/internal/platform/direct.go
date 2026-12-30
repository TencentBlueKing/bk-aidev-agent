package platform

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
	"unicode/utf8"
)

func matchesType(v any, kind any) bool {
	switch x := v.(type) {
	case string:
		return kind == "string"
	case json.Number:
		return kind == "number" || kind == "integer" && !strings.ContainsAny(x.String(), ".eE")
	case bool:
		return kind == "boolean"
	case object:
		return kind == "object"
	case []any:
		return kind == "array"
	}
	return false
}
func directRequest(ctx context.Context, target, props, args object) (*http.Request, error) {
	raw, _ := target["url"].(string)
	method, _ := target["method"].(string)
	origin, err := remote(raw)
	if err != nil || origin.Scheme != "https" && target["allow_http"] != true || origin.RawQuery != "" || origin.ForceQuery || strings.ContainsAny(raw, "\\#") || strings.ContainsAny(origin.Host, "{}") {
		return nil, invalid
	}
	part := "body"
	switch method {
	case "GET", "HEAD", "DELETE":
		part = "query"
	case "POST", "PATCH", "PUT":
	default:
		return nil, invalid
	}
	params := object{}
	query := url.Values{}
	for key, schema := range props {
		loc, name, _ := strings.Cut(key, "__")
		prop, ok := schema.(object)
		if !ok || name == "" || loc != "path" && loc != part {
			return nil, invalid
		}
		v, exists := args[key]
		if !exists {
			v = prop["default"]
			if v == nil || v == "" {
				continue
			}
		}
		if !matchesType(v, prop["type"]) {
			return nil, invalid
		}
		switch loc {
		case "path":
			value := fmt.Sprint(v)
			if value == "" || value == "." || value == ".." || strings.ContainsAny(value, "/\\%?#{}") || strings.IndexFunc(value, func(c rune) bool { return c < 32 || c == 127 }) >= 0 {
				return nil, invalid
			}
			raw = strings.ReplaceAll(raw, "{"+name+"}", url.PathEscape(value))
		case "body":
			params[name] = v
		case "query":
			if values, ok := v.([]any); ok {
				for _, item := range values {
					query.Add(name, fmt.Sprint(item))
				}
			} else {
				query.Set(name, fmt.Sprint(v))
			}
		}
	}
	u, err := remote(raw)
	if err != nil || origin.Scheme != u.Scheme || origin.Host != u.Host || strings.ContainsAny(u.Path, "{}") {
		return nil, invalid
	}
	var body []byte
	if part == "query" {
		u.RawQuery = query.Encode()
	} else {
		body, err = json.Marshal(params)
		if err != nil {
			return nil, invalid
		}
	}
	req, err := http.NewRequestWithContext(ctx, method, u.String(), bytes.NewReader(body))
	if err != nil {
		return nil, invalid
	}
	if part == "body" {
		req.Header.Set("Content-Type", "application/json")
	}
	return req, nil
}
func (r *modelRoute) direct(ctx context.Context, target, props, args object) (string, error) {
	req, err := directRequest(ctx, target, props, args)
	if err != nil {
		return "", invalid
	}
	token, _ := r.token.Load().(string)
	if token == "" {
		return "", invalid
	}
	injectParent(req)
	setToolAuth(req, r.config.Tenant, token)
	client := r.client(30 * time.Second)
	defer client.CloseIdleConnections()
	resp, err := client.Do(req)
	if err != nil {
		return "", invalid
	}
	defer resp.Body.Close()
	if resp.StatusCode/100 != 2 {
		return "", invalid
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, (1<<20)+1))
	if err != nil || len(raw) > 1<<20 || !utf8.Valid(raw) || bytes.Contains(raw, []byte(token)) {
		return "", invalid
	}
	return string(raw), nil
}
