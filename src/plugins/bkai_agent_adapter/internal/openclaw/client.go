// Package openclaw implements the loopback OpenClaw Gateway v4 protocol.
package openclaw

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

type object = map[string]any

var (
	invalid        = errors.New("invalid OpenClaw gateway response")
	ErrExecution   = errors.New("OpenClaw execution failed")
	ErrSession     = errors.New("OpenClaw session cannot be recovered")
	ErrAttachments = errors.New("OpenClaw rejected attachments")
)

func uuid() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	b[6] = b[6]&15 | 64
	b[8] = b[8]&63 | 128
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[:4], b[4:6], b[6:8], b[8:10], b[10:]), nil
}
func enabled(key string) bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv(key))) {
	case "0", "false", "no", "off":
		return false
	}
	return true
}

type frame struct {
	Type    string          `json:"type"`
	ID      string          `json:"id"`
	Event   string          `json:"event"`
	OK      bool            `json:"ok"`
	Payload object          `json:"payload"`
	Error   json.RawMessage `json:"error"`
}

// A single goroutine owns all commands. The reader only demultiplexes
// transport frames so cancellation can race the prompt acknowledgement.
type Client struct {
	once      sync.Once
	ws        *websocket.Conn
	frames    chan frame
	done      chan struct{}
	stopped   chan struct{}
	key, work string
}

func dial(ctx context.Context, address, token string) (*Client, error) {
	host, _, err := net.SplitHostPort(address)
	if err != nil || host != "127.0.0.1" || token == "" {
		return nil, invalid
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	d := websocket.Dialer{HandshakeTimeout: 15 * time.Second}
	ws, resp, err := d.DialContext(ctx, "ws://"+address+"/", nil)
	if err != nil {
		if resp != nil {
			resp.Body.Close()
		}
		return nil, invalid
	}
	ws.SetReadLimit(16 << 20)
	c := &Client{ws: ws, frames: make(chan frame, 16), done: make(chan struct{}), stopped: make(chan struct{})}
	go c.read()
	if err = c.hello(ctx, token); err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}
func (c *Client) read() {
	defer close(c.stopped)
	defer close(c.frames)
	for {
		var f frame
		_, raw, err := c.ws.ReadMessage()
		if err != nil {
			return
		}
		if json.Unmarshal(raw, &f) != nil {
			continue
		}
		select {
		case c.frames <- f:
		case <-c.done:
			return
		}
	}
}
func (c *Client) Close() { c.once.Do(func() { close(c.done); c.ws.Close(); <-c.stopped }) }
func (c *Client) send(method string, params object) (string, error) {
	return c.sendWithParent(method, params, "")
}
func (c *Client) sendWithParent(method string, params object, parent string) (string, error) {
	id, err := uuid()
	if err != nil {
		return "", err
	}
	c.ws.SetWriteDeadline(time.Now().Add(5 * time.Second))
	envelope := object{"type": "req", "method": method, "id": id, "params": params}
	if method == "chat.send" && parent != "" {
		envelope["traceparent"] = parent
	}
	return id, c.ws.WriteJSON(envelope)
}
func (c *Client) request(ctx context.Context, method string, params object) (object, error) {
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	id, err := c.send(method, params)
	if err != nil {
		return nil, err
	}
	timer := time.NewTimer(30 * time.Second)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-timer.C:
			return nil, invalid
		case f, ok := <-c.frames:
			if !ok {
				return nil, invalid
			}
			if f.Type != "res" || f.ID != id {
				continue
			}
			if !f.OK {
				if method == "sessions.resolve" {
					return nil, ErrSession
				}
				return nil, invalid
			}
			return f.Payload, nil
		}
	}
}
func (c *Client) hello(ctx context.Context, token string) error {
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case f, ok := <-c.frames:
			if !ok {
				return invalid
			}
			if f.Type != "event" || f.Event != "connect.challenge" {
				continue
			}
			nonce, _ := f.Payload["nonce"].(string)
			if strings.TrimSpace(nonce) == "" {
				return invalid
			}
			_, err := c.request(ctx, "connect", object{
				"minProtocol": 4, "maxProtocol": 4, "role": "operator", "scopes": []string{"operator.admin"},
				"caps":   []string{"exec-approvals", "tool-events", "no-question-input"},
				"auth":   object{"token": token},
				"client": object{"id": "cli", "displayName": "AIDev Adapter", "version": "acp", "mode": "cli", "platform": runtime.GOOS},
			})
			return err
		}
	}
}
func (c *Client) Select(ctx context.Context, work, saved string) (string, error) {
	id := saved
	if id == "" {
		var err error
		id, err = uuid()
		if err != nil {
			return "", err
		}
	}
	key := "acp-bridge:" + id
	if saved != "" {
		for _, candidate := range []string{key, "agent:main:" + key} {
			result, err := c.request(ctx, "sessions.resolve", object{"key": candidate})
			if err != nil && !errors.Is(err, ErrSession) {
				return "", err
			}
			resolved, _ := result["key"].(string)
			if strings.TrimSpace(resolved) != "" {
				key = resolved
				break
			}
			if candidate != key {
				return "", ErrSession
			}
		}
	} else if !enabled("AIDEV_OPENCLAW_SKIP_SESSION_CREATE") {
		result, err := c.request(ctx, "sessions.create", object{"key": key, "cwd": work})
		if err != nil {
			return "", err
		}
		if v, ok := result["key"].(string); ok && strings.TrimSpace(v) != "" {
			key = strings.TrimSpace(v)
		}
	}
	c.key, c.work = key, work
	return id, nil
}
func confirmed(payload object, run string) bool {
	ids, _ := payload["runIds"].([]any)
	for _, id := range ids {
		if id == run && payload["aborted"] == true {
			return true
		}
	}
	return false
}
func attachmentRejection(raw json.RawMessage) bool {
	var e struct {
		Message string `json:"message"`
	}
	if json.Unmarshal(raw, &e) != nil {
		return false
	}
	text := strings.ToLower(e.Message)
	for _, part := range []string{"attachment", "additional properties", "unknown field", "unexpected property", "unsupported", "invalid params"} {
		if strings.Contains(text, part) {
			return true
		}
	}
	return false
}
func (c *Client) Prompt(ctx context.Context, shutdown <-chan struct{}, blocks []object, update func(object) error) (string, error) {
	return c.PromptWithParent(ctx, shutdown, blocks, update, "")
}
func (c *Client) PromptWithParent(ctx context.Context, shutdown <-chan struct{}, blocks []object, update func(object) error, parent string) (string, error) {
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	if c.key == "" || len(blocks) == 0 {
		return "", invalid
	}
	text, ok := blocks[0]["text"].(string)
	message := "[Working directory: " + c.work + "]\n\n" + text
	if !ok || len(message) > 2<<20 {
		return "", invalid
	}
	run, err := uuid()
	if err != nil {
		return "", err
	}
	params := object{"sessionKey": c.key, "message": message, "idempotencyKey": run}
	if len(blocks) > 1 {
		var images []object
		for _, b := range blocks[1:] {
			if b["type"] != "image" {
				return "", invalid
			}
			images = append(images, object{"type": "image", "mimeType": b["mimeType"], "content": b["data"]})
		}
		params["attachments"] = images
	}
	id, err := c.sendWithParent("chat.send", params, parent)
	if err != nil {
		return "", err
	}
	state := newStream(update)
	cancel := ctx.Done()
	var abort string
	var deadline <-chan time.Time
	acknowledged := false
	for {
		select {
		case <-cancel:
			cancel = nil
			abort, err = c.send("chat.abort", object{"sessionKey": c.key, "runId": run})
			if err != nil {
				return "", err
			}
			grace := 30 * time.Second
			if ctx.Err() == context.DeadlineExceeded {
				grace = 2 * time.Second
			}
			timer := time.NewTimer(grace)
			defer timer.Stop()
			deadline = timer.C
		case <-deadline:
			return "", ctx.Err()
		case <-shutdown:
			if abort == "" {
				_, _ = c.send("chat.abort", object{"sessionKey": c.key, "runId": run})
			}
			return "", context.Canceled
		case f, ok := <-c.frames:
			if !ok {
				return "", invalid
			}
			if f.Type == "res" {
				if abort != "" && f.ID == abort && f.OK && confirmed(f.Payload, run) {
					return "cancelled", nil
				}
				if f.ID != id || acknowledged {
					continue
				}
				acknowledged = true
				if !f.OK {
					if len(blocks) > 1 && !state.emitted && abort == "" && attachmentRejection(f.Error) {
						return "", ErrAttachments
					}
					return "", ErrExecution
				}
				status, _ := f.Payload["status"].(string)
				switch strings.ToLower(strings.TrimSpace(status)) {
				case "ok":
					return "end_turn", nil
				case "error", "timeout":
					return "", ErrExecution
				}
				continue
			}
			// Broadcast requests can lack ownership hints. A deny is scoped to
			// the approval id, never to the unrelated active chat on this socket.
			if f.Type == "event" && (f.Event == "exec.approval.requested" || f.Event == "agent" && f.Payload["stream"] == "approval") {
				if rid, _ := f.Payload["runId"].(string); rid != "" && rid != run {
					continue
				}
				if key, _ := f.Payload["sessionKey"].(string); key != "" && key != c.key && key != "agent:main:"+c.key {
					continue
				}
				data := f.Payload
				if f.Event == "agent" {
					data, _ = data["data"].(object)
				}
				approval, _ := data["id"].(string)
				if approval == "" {
					approval, _ = data["approvalId"].(string)
				}
				if approval != "" {
					if _, err = c.send("exec.approval.resolve", object{"id": approval, "decision": "deny"}); err != nil {
						return "", err
					}
				}
				continue
			}
			if f.Type != "event" || f.Event != "agent" && f.Event != "chat" {
				continue
			}
			key, hasKey := f.Payload["sessionKey"].(string)
			rid, validID := f.Payload["runId"].(string)
			if f.Payload["runId"] != nil && !validID {
				continue
			}
			if !hasKey || key == "" || rid != "" && rid != run || rid == "" && key != c.key {
				continue
			}
			if rid == run {
				c.key = key
			}
			if f.Event == "chat" && f.Payload["state"] == "aborted" && rid != run {
				continue
			}
			reason, e := state.consume(f)
			if e != nil || reason != "" {
				return reason, e
			}
		}
	}
}
