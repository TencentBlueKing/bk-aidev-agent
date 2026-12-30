package isolation

import (
	"context"
	"os/exec"
	"syscall"
	"time"
)

// Own a newly started Setpgid leader. Keep the leader unreaped until the
// last signal so its numeric process group cannot be assigned to another job.
func Supervise(cmd *exec.Cmd, grace time.Duration) (<-chan struct{}, func() error) {
	return supervise(cmd.Process.Pid, grace, cmd.Wait)
}
func supervise(pid int, grace time.Duration, wait func() error) (<-chan struct{}, func() error) {
	done := make(chan struct{})
	stop := make(chan struct{})
	var result error
	go func() {
		defer close(done)
		exited := make(chan struct{})
		go func() { waitLeader(pid); close(exited) }()
		select {
		case <-stop:
			if grace > 0 {
				_ = syscall.Kill(-pid, syscall.SIGTERM)
				timer := time.NewTimer(grace)
				select {
				case <-exited:
				case <-timer.C:
				}
				timer.Stop()
			}
		case <-exited:
		}
		_ = syscall.Kill(-pid, syscall.SIGKILL)
		<-exited
		result = wait()
	}()
	return done, func() error {
		select {
		case stop <- struct{}{}:
		case <-done:
		}
		<-done
		return result
	}
}

func RunGroup(ctx context.Context, cmd *exec.Cmd) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	done, stop := Supervise(cmd, 0)
	select {
	case <-ctx.Done():
		stop()
		return ctx.Err()
	case <-done:
		return stop()
	}
}
