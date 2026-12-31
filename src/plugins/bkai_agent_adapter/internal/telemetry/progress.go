package telemetry

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
	"unicode"
)

// The endpoint cannot nominate a new recipient for a registration ticket.
func origin(raw string) (string, string, int) {
	if strings.ContainsAny(raw, "#\\") || strings.IndexFunc(raw, func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) }) >= 0 {
		return "", "", 0
	}
	u, err := url.Parse(raw)
	if err != nil || u.User != nil || u.Hostname() == "" || strings.HasSuffix(u.Host, ":") || strings.Contains(u.Host, "%") {
		return "", "", 0
	}
	port := 443
	switch u.Scheme {
	case "ws", "http":
		port = 80
	case "wss", "https":
	default:
		return "", "", 0
	}
	if p := u.Port(); p != "" {
		port, err = strconv.Atoi(p)
		if err != nil || port < 1 || port > 65535 {
			return "", "", 0
		}
	}
	return u.Scheme, strings.ToLower(u.Hostname()), port
}
func trustedProgress(endpoint, channel, platform string) bool {
	scheme, host, port := origin(endpoint)
	if strings.Contains(endpoint, "?") || scheme != "http" && scheme != "https" {
		return false
	}
	c, h, p := origin(channel)
	if h == host && p == port && (scheme == "http" && c == "ws" || scheme == "https" && c == "wss") {
		return true
	}
	c, h, p = origin(platform)
	return scheme == "https" && c == "https" && h == host && p == port
}

type progressPost struct {
	body     []byte
	attempts int
}
type progress struct {
	queue  chan progressPost
	done   chan struct{}
	cancel context.CancelFunc
}

func newProgress(platform, app, tenant, ticket string) *progress {
	endpoint := os.Getenv("AIDEV_STARTUP_PROGRESS_URL")
	if !trustedProgress(endpoint, os.Getenv("CHANNEL_RUNNER_URL"), platform) {
		return nil
	}
	if override := os.Getenv("AIDEV_STARTUP_PROGRESS_TICKET"); override != "" {
		ticket = override
	}
	if ticket == "" || strings.ContainsAny(ticket, "\r\n") {
		return nil
	}
	if v := os.Getenv("AIDEV_STARTUP_PROGRESS_APP_CODE"); v != "" {
		app = v
	}
	if v := os.Getenv("AIDEV_STARTUP_PROGRESS_TENANT_ID"); v != "" {
		tenant = v
	}
	headers := http.Header{}
	headers.Set("X-Startup-Ticket", ticket)
	headers.Set("Content-Type", "application/json")
	if token := os.Getenv("AIDEV_ACCESS_TOKEN"); token != "" && app != "" {
		auth := record{"bk_app_code": app, "access_token": token}
		if secret := os.Getenv("AIDEV_APP_SECRET"); secret != "" && strings.HasPrefix(strings.ToLower(endpoint), "https://") {
			auth["bk_app_secret"] = secret
		}
		raw, _ := json.Marshal(auth)
		headers.Set("X-Bkapi-Authorization", string(raw))
		headers.Set("X-Bk-Tenant-Id", tenant)
	}
	ctx, cancel := context.WithCancel(context.Background())
	p := &progress{queue: make(chan progressPost, 12), done: make(chan struct{}), cancel: cancel}
	go func() {
		defer close(p.done)
		client := &http.Client{Transport: &http.Transport{}, Timeout: 2 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
		defer client.CloseIdleConnections()
		for post := range p.queue {
			for attempt := 0; attempt < post.attempts && ctx.Err() == nil; attempt++ {
				req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(post.body))
				if err != nil {
					break
				}
				req.Header = headers.Clone()
				resp, err := client.Do(req)
				if err != nil {
					continue
				}
				resp.Body.Close()
				if resp.StatusCode < 500 {
					break
				}
			}
		}
	}()
	return p
}
func (p *progress) send(event record) {
	if p == nil {
		return
	}
	// Channel deduplicates spans by ID and accepts a terminal event once.
	attempts := 1
	if event["outcome"] == "failed" || event["spans"] != nil {
		attempts = 2
	}
	raw, err := json.Marshal(event)
	if err == nil {
		select {
		case p.queue <- progressPost{raw, attempts}:
		default:
		}
	}
}
func (p *progress) close() {
	if p == nil {
		return
	}
	close(p.queue)
	go func() {
		defer p.cancel()
		select {
		case <-p.done:
		case <-time.After(4 * time.Second):
		}
	}()
}
