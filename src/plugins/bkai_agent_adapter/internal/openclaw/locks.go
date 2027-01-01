package openclaw

import (
	"bytes"
	"context"
	"encoding/json"
	"os/exec"
	"regexp"
	"syscall"
	"time"

	"aidev/adapter/internal/isolation"
)

var confirmation = regexp.MustCompile("^[0-9a-f]{64}$")

type recoveryOutput struct{ buf bytes.Buffer }

func (b *recoveryOutput) Write(p []byte) (int, error) {
	if b.buf.Len()+len(p) > 1<<20 {
		return 0, invalid
	}
	return b.buf.Write(p)
}

// Only the gateway CLI may inspect and retire a persistent engine lock.
// Never open the engine's SQLite database from the adapter.
func recoverLock(ctx context.Context, binary string, env []string, work string) error {
	run := func(extra ...string) (object, error) {
		ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
		defer cancel()
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		cmd := exec.Command(binary, append([]string{"gateway", "recover-lock", "--json"}, extra...)...)
		cmd.Dir = work
		cmd.Env = env
		cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
		var buf recoveryOutput
		cmd.Stdout = &buf
		if err := isolation.Restrict(cmd); err != nil {
			return nil, err
		}
		if err := isolation.RunGroup(ctx, cmd); err != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			return nil, invalid
		}
		var reply object
		if json.Unmarshal(buf.buf.Bytes(), &reply) != nil {
			return nil, invalid
		}
		return reply, nil
	}
	inspection, err := run()
	if err != nil {
		return err
	}
	if inspection["present"] == false {
		return nil
	}
	code, _ := inspection["confirmation"].(string)
	if inspection["present"] != true || !confirmation.MatchString(code) {
		return invalid
	}
	result, err := run("--confirm", code)
	if err != nil {
		return err
	}
	if result["recovered"] != true {
		return invalid
	}
	return nil
}
