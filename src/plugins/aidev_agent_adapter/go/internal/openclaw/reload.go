package openclaw

import (
	"context"
	"math"
	"os"
	"strconv"
	"strings"
	"time"
)

func reloadTimeout() time.Duration {
	seconds, err := strconv.ParseFloat(strings.TrimSpace(os.Getenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS")), 64)
	if err != nil || math.IsNaN(seconds) || seconds < 1e-9 || seconds >= float64(math.MaxInt64)/1e9 {
		return 60 * time.Second
	}
	return time.Duration(seconds * 1e9)
}

func (c *Client) applied(ctx context.Context) (string, error) {
	reply, err := c.request(ctx, "config.get", object{})
	if err != nil {
		return "", err
	}
	hash, _ := reply["configRevisionHash"].(string)
	if reply["valid"] != true || reply["appliedConfigHash"] != hash {
		return "", nil
	}
	return hash, nil
}

// Reload runs on a dedicated control connection. A published file is not a
// receipt: the gateway must also confirm that its active revision changed.
func (p *Process) Reload(ctx context.Context, publish func() (bool, error), workspace string, refresh bool) error {
	ctx, cancel := context.WithTimeout(ctx, reloadTimeout())
	defer cancel()
	client, err := p.Connect(ctx)
	if err != nil {
		return err
	}
	defer client.Close()
	previous, err := client.applied(ctx)
	if err != nil || previous == "" {
		return invalid
	}
	changed, err := publish()
	if err != nil {
		return err
	}
	for changed {
		hash, err := client.applied(ctx)
		if err != nil {
			return err
		}
		if hash != "" && hash != previous {
			break
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-p.done:
			return invalid
		case <-time.After(100 * time.Millisecond):
		}
	}
	if refresh {
		result, err := client.request(ctx, "skills.status", object{"refresh": true})
		if _, ok := result["skills"].([]any); err != nil || !ok || result["workspaceDir"] != workspace {
			return invalid
		}
	}
	select {
	case <-p.done:
		return invalid
	default:
		return ctx.Err()
	}
}
