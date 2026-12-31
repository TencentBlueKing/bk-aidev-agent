package runner

import (
	"context"
	"os"
	"regexp"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
)

// This object belongs to one installer goroutine until it sends the result
// to the connection loop. Nothing here grants access or confirms a reload.
type UpgradeTiming struct {
	HermesHandoff bool   `json:"-"`
	Discard       func() `json:"-"`
	Handoff       bool   `json:"-"`
	Install       *int64 `json:"install_ms"`
	Verify        *int64 `json:"verify_ms"`
	Failure       string `json:"failed_stage"`
	parent, state string
	prepared      int64
}
type timingKey struct{}

func InstallerTiming(ctx context.Context) *UpgradeTiming {
	v, _ := ctx.Value(timingKey{}).(*UpgradeTiming)
	return v
}
func monotonicNS() int64 {
	var ts unix.Timespec
	if unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts) != nil {
		return 0
	}
	return ts.Nano()
}
func (v *UpgradeTiming) report(fields object) object {
	if v == nil {
		return fields
	}
	if v.Install != nil && *v.Install >= 0 {
		fields["install_ms"] = *v.Install
	}
	if v.Verify != nil && *v.Verify >= 0 {
		fields["verify_ms"] = *v.Verify
	}
	if v.Failure == "install" || v.Failure == "verify" {
		fields["failed_stage"] = v.Failure
	}
	return fields
}

var upgradeParent = regexp.MustCompile(`^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$`)

func (v *UpgradeTiming) RestartEnvironment(env []string) []string {
	if v == nil {
		return env
	}
	if now := monotonicNS(); v.prepared > 0 && now >= v.prepared {
		env = append(env, "AIDEV_UPGRADE_PREPARED_NS="+strconv.FormatInt(v.prepared, 10), "AIDEV_UPGRADE_EXEC_NS="+strconv.FormatInt(now, 10))
	}
	parts := upgradeParent.FindStringSubmatch(v.parent)
	if parts != nil && strings.Trim(parts[1], "0") != "" && strings.Trim(parts[2], "0") != "" {
		env = append(env, "AIDEV_STARTUP_TRACEPARENT="+v.parent)
		if len(v.state) > 0 && len(v.state) <= 512 && strings.IndexFunc(v.state, func(r rune) bool { return r < 32 || r > 126 }) < 0 {
			env = append(env, "AIDEV_STARTUP_TRACESTATE="+v.state)
		}
	}
	return env
}

func restartTimings() object {
	first, last := os.Getenv("AIDEV_UPGRADE_PREPARED_NS"), os.Getenv("AIDEV_UPGRADE_EXEC_NS")
	if first == "" && last == "" {
		return nil
	}
	os.Unsetenv("AIDEV_UPGRADE_PREPARED_NS")
	os.Unsetenv("AIDEV_UPGRADE_EXEC_NS")
	start, e1 := strconv.ParseUint(first, 10, 63)
	end, e2 := strconv.ParseUint(last, 10, 63)
	now := monotonicNS()
	if e1 != nil || e2 != nil || len(first) > 20 || len(last) > 20 || now <= 0 || start > end || end > uint64(now) {
		return nil
	}
	return object{"exit_ms": (end - start) / 1000000, "restart_ms": (uint64(now) - end) / 1000000}
}
