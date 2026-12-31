package isolation

import "golang.org/x/sys/unix"

func waitLeader(pid int) {
	fd, err := unix.Kqueue()
	if err != nil {
		return
	}
	defer unix.Close(fd)
	changes := []unix.Kevent_t{{Ident: uint64(pid), Filter: unix.EVFILT_PROC, Flags: unix.EV_ADD | unix.EV_ONESHOT, Fflags: unix.NOTE_EXIT}}
	var events [1]unix.Kevent_t
	for {
		_, err = unix.Kevent(fd, changes, events[:], nil)
		if err != unix.EINTR {
			return
		}
	}
}
