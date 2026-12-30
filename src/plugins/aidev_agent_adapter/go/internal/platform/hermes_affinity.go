package platform

import (
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"sync"
	"syscall"
	"time"

	"aidev/adapter/internal/isolation"
)

var gatewayScope = regexp.MustCompile("^gwk_[0-9a-f]{24}$")

// A Gateway task may use a rotating affinity value instead of its ACP
// session ID. Accept it only after the private observer attests to this turn.
type hermesAffinity struct {
	mu              sync.Mutex
	socket          *net.UnixConn
	shortDir        string
	session, key    string
	started, latest int64
}

func (a *hermesAffinity) listen(dir string, env map[string]string) {
	path := filepath.Join(dir, "a.sock")
	if len(path) >= 104 {
		temp, err := os.MkdirTemp("/tmp", "aidev-affinity-")
		if err != nil {
			return
		}
		a.shortDir = temp
		if isolation.Traversable(temp) != nil {
			return
		}
		path = filepath.Join(temp, "a.sock")
	}
	sock, err := net.ListenUnixgram("unixgram", &net.UnixAddr{Name: path, Net: "unixgram"})
	if err != nil {
		return
	}
	if os.Chmod(path, 0600) != nil || isolation.GrantSocket(path) != nil {
		sock.Close()
		return
	}
	a.socket = sock
	env["AIDEV_HERMES_OBSERVER_SOCKET"] = path
}
func (a *hermesAffinity) bind(session string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.drain()
	a.session = session
	a.started = time.Now().UnixNano()
	a.latest = 0
	a.key = ""
}
func (a *hermesAffinity) matches(hint string) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.session == "" {
		return false
	}
	drained := a.drain()
	if hint == a.session {
		return true
	}
	if a.socket == nil || !gatewayScope.MatchString(hint) {
		return false
	}
	return drained && a.key == hint
}
func (a *hermesAffinity) drain() bool {
	if a.socket == nil {
		return false
	}
	raw, err := a.socket.SyscallConn()
	if err != nil {
		return false
	}

	// Drain synchronously: the pre-request datagram can arrive immediately
	// before HTTP dispatch and must be considered before authorizing the call.
	drained := false
	err = raw.Control(func(fd uintptr) {
		drained = a.receiveAll(func(buf []byte) (int, error) {
			n, _, e := syscall.Recvfrom(int(fd), buf, syscall.MSG_DONTWAIT)
			return n, e
		})
	})
	return err == nil && drained
}
func (a *hermesAffinity) receiveAll(read func([]byte) (int, error)) bool {
	var buf [4097]byte
	for i := 0; i < 4096; {
		n, e := read(buf[:])
		if e == syscall.EINTR {
			continue
		}
		if e != nil {
			return e == syscall.EAGAIN
		}
		i++
		if n > 0 && n < len(buf) {
			a.observe(buf[:n])
		}
	}
	return false
}
func (a *hermesAffinity) observe(packet []byte) {
	var fields []json.RawMessage
	if json.Unmarshal(packet, &fields) != nil || len(fields) != 4 {
		return
	}
	var kind, session string
	var key *string
	var ns int64
	if json.Unmarshal(fields[0], &kind) != nil || kind != "affinity" || json.Unmarshal(fields[1], &session) != nil || session != a.session ||
		json.Unmarshal(fields[2], &key) != nil || json.Unmarshal(fields[3], &ns) != nil || ns < a.started-256 || ns < a.latest || ns > time.Now().UnixNano()+256 {
		return
	}
	if key != nil && !gatewayScope.MatchString(*key) {
		return
	}
	a.latest = ns
	a.key = ""
	if key != nil {
		a.key = *key
	}
}
