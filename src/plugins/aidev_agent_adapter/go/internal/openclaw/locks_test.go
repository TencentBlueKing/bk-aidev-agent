package openclaw

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestRecoveryRequiresExplicitConfirmation(t *testing.T) {
	dir := t.TempDir()
	binary := filepath.Join(dir, "openclaw")
	code := strings.Repeat("a", 64)
	script := `#!/bin/sh
[ "$1 $2 $3" = "gateway recover-lock --json" ] || exit 1
if [ "$#" = 3 ]; then
 echo "$REPORT"
else
 [ "$#" = 5 ] && [ "$4" = "--confirm" ] && [ "$5" = "$CODE" ] || exit 2
 echo called >>calls
 echo "$RESULT"
fi
`
	if err := os.WriteFile(binary, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	valid := `{"present":true,"confirmation":"` + code + `"}`
	for _, tc := range []struct {
		report, result string
		ok             bool
	}{
		{`{"present":false}`, "", true}, {"null", "", false}, {`{"present":1}`, "", false}, {`{"present":true,"confirmation":"bad"}`, "", false},
		{valid, `{"recovered":false}`, false}, {valid, `{"recovered":true}`, true},
	} {
		err := recoverLock(context.Background(), binary, []string{"REPORT=" + tc.report, "RESULT=" + tc.result, "CODE=" + code}, dir)
		if (err == nil) != tc.ok {
			t.Fatal("incorrect recovery decision")
		}
	}
	b, err := os.ReadFile(filepath.Join(dir, "calls"))
	if err != nil || string(b) != "called\ncalled\n" {
		t.Fatal("unexpected confirmation count")
	}
}
func TestRecoveryCancelledAndOutputBounded(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if recoverLock(ctx, "missing", nil, t.TempDir()) != context.Canceled {
		t.Fatal("launched after cancel")
	}
	var output recoveryOutput
	if _, e := output.Write(make([]byte, 1<<20+1)); e == nil {
		t.Fatal("unbounded output")
	}
}
func TestReloadTimeoutValidation(t *testing.T) {
	for _, s := range []string{"0", "NaN", "-1", "+Inf", "bad", "1e300"} {
		t.Setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", s)
		if reloadTimeout() != time.Minute {
			t.Fatal("unsafe timeout")
		}
	}
	t.Setenv("AIDEV_OPENCLAW_RELOAD_TIMEOUT_SECONDS", "0.25")
	if reloadTimeout() != 250*time.Millisecond {
		t.Fatal("ignored override")
	}
}
