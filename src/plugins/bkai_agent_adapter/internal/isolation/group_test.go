package isolation

import (
	"os"
	"os/exec"
	"syscall"
	"testing"
	"time"
)

func TestSuperviseReapsDescendants(t *testing.T) {
	for _, script := range []string{"sleep 12 & echo x", "trap '' TERM; sleep 12 & echo x; wait"} {
		r, w, e := os.Pipe()
		if e != nil {
			t.Fatal(e)
		}
		cmd := exec.Command("/bin/sh", "-c", script)
		cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
		cmd.Stdout = w
		if e = cmd.Start(); e != nil {
			t.Fatal(e)
		}
		w.Close()
		_, stop := Supervise(cmd, 100*time.Millisecond)
		var b [2]byte
		if _, e = r.Read(b[:]); e != nil {
			t.Fatal("not started")
		}
		stop()
		stop()
		end := make(chan int, 1)
		go func() { n, _ := r.Read(b[:]); end <- n }()
		select {
		case <-time.After(2 * time.Second):
			t.Fatal("orphan retained pipe")
		case <-end:
		}
		r.Close()
	}
}
