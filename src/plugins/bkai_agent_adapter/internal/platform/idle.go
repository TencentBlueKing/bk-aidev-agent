package platform

import (
	"context"
	"io"
	"net/http"
	"os"
	"time"
)

// Bound waiting for headers and each upstream read independently. Slow
// downstream consumers and long streams do not consume the next read budget.
type idleTransport struct {
	base    http.RoundTripper
	timeout time.Duration
}

func (tr idleTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	ctx, cancel := context.WithCancel(r.Context())
	timer := time.AfterFunc(tr.timeout, cancel)
	resp, err := tr.base.RoundTrip(r.WithContext(ctx))
	if !timer.Stop() {
		cancel()
		if resp != nil {
			resp.Body.Close()
		}
		return nil, os.ErrDeadlineExceeded
	}
	if err != nil {
		cancel()
		return nil, err
	}
	resp.Body = &idleBody{resp.Body, tr.timeout, cancel}
	return resp, nil
}
func (tr idleTransport) CloseIdleConnections() {
	if closer, ok := tr.base.(interface{ CloseIdleConnections() }); ok {
		closer.CloseIdleConnections()
	}
}

type idleBody struct {
	io.ReadCloser
	timeout time.Duration
	cancel  context.CancelFunc
}

func (b *idleBody) Read(buf []byte) (int, error) {
	timer := time.AfterFunc(b.timeout, b.cancel)
	n, err := b.ReadCloser.Read(buf)
	if !timer.Stop() {
		return n, os.ErrDeadlineExceeded
	}
	return n, err
}
func (b *idleBody) Close() error { b.cancel(); return b.ReadCloser.Close() }
