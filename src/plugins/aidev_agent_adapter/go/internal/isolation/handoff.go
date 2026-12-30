package isolation

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"golang.org/x/sys/unix"
	"io"
	"net"
	"os"
	"regexp"
	"runtime"
	"strconv"
	"syscall"
	"time"
)

const handoffFD = "AIDEV_OPENCLAW_HANDOFF_FD"

var handoffToken = regexp.MustCompile(`^[a-zA-Z0-9_-]{32,128}$`)
var badHandoff = errors.New("invalid gateway handoff")

// HermesLease describes the native runtime, never platform credentials.
// The python v1 identity is derived from YAML and cannot attest to this profile.
type HermesLease struct {
	Command, Profile, Files                       [32]byte
	Revision, Scope, Key, Builtin, Observer, Home string
	Generation                                    int64
	Device, Inode                                 uint64
	ObserverFD                                    int
}

// Handoff is consumed exactly once, before starting any goroutines that
// launch engines. The parent PID survives exec. Never read a PID from a PV.
type Handoff struct {
	Hermes             *HermesLease
	Observer           *net.UnixConn
	Engine, Root, Path string
	Port, PID          int
	Environment        map[string]string
	Model, Trace       net.Listener
	TraceToken         string
	Done               <-chan struct{}
	Stop               func() error
}

func (*Handoff) String() string   { return "gateway handoff" }
func (*Handoff) GoString() string { return "gateway handoff" }

// ForEngine retires incompatible children before synchronization touches the
// runtime home. Legacy Python Hermes only provides opaque YAML and prompt
// digests. It cannot transfer the observer or authenticate a native profile.
// A compatible wire format still requires full validation by AdoptGateway.
func (h *Handoff) ForEngine(engine string) *Handoff {
	if h == nil {
		return nil
	}
	switch engine {
	case "hermes":
		if h.Engine == engine && h.Hermes != nil {
			return h
		}
	case "openclaw":
		if h.Engine == "" {
			return h
		}
	}
	h.Close()
	return nil
}

func (h *Handoff) Close() {
	if h == nil {
		return
	}
	h.TraceToken = ""
	if h.Observer != nil {
		h.Observer.Close()
		h.Observer = nil
	}
	h.Hermes = nil
	h.Environment = nil
	if h.Stop != nil {
		h.Stop()
		h.Stop = nil
	}
	if h.Model != nil {
		h.Model.Close()
		h.Model = nil
	}
	if h.Trace != nil {
		h.Trace.Close()
		h.Trace = nil
	}
}

func inheritedListener(fd int) (net.Listener, error) {
	if fd < 3 {
		return nil, badHandoff
	}
	address, e := syscall.Getsockname(fd)
	sa, ok := address.(*syscall.SockaddrInet4)
	if e != nil || !ok || sa.Addr != [4]byte{127, 0, 0, 1} || sa.Port == 0 {
		return nil, badHandoff
	}
	if runtime.GOOS == "linux" {
		listening, e := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_ACCEPTCONN)
		if e != nil || listening != 1 {
			return nil, badHandoff
		}
	}
	syscall.CloseOnExec(fd)
	f := os.NewFile(uintptr(fd), "gateway-listener")
	defer f.Close()
	ln, e := net.FileListener(f)
	if e != nil {
		return nil, badHandoff
	}
	return ln, nil
}
func ReceiveHandoff(sandbox string) (*Handoff, error) {
	raw, present := os.LookupEnv(handoffFD)
	if !present {
		return nil, nil
	}
	os.Unsetenv(handoffFD)
	fd, e := strconv.Atoi(raw)
	if e != nil || fd < 3 || sandbox == "" {
		return nil, badHandoff
	}
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Nlink != 0 || int(st.Uid) != os.Geteuid() || st.Mode&0077 != 0 || st.Size <= 0 || st.Size > 1<<20 {
		return nil, badHandoff
	}
	f := os.NewFile(uintptr(fd), "gateway-handoff")
	defer f.Close()
	var wire struct {
		Owner      int
		Sandbox    string
		Listeners  map[string]int
		TraceToken string `json:"trace_token"`
		Gateway    struct {
			Hermes             *HermesLease `json:"go_hermes_v1"`
			Engine, Root, Path string
			PID, Port          int
			Environment        map[string]string
		}
	}
	data, e := io.ReadAll(io.LimitReader(f, 1<<20+1))
	if e != nil || int64(len(data)) != st.Size || json.Unmarshal(data, &wire) != nil || wire.Owner != os.Getpid() || wire.Sandbox != sandbox {
		return nil, badHandoff
	}
	g := wire.Gateway
	if g.PID <= 1 {
		return nil, badHandoff
	}
	// WNOHANG proves direct parentage without reaping a live child. No other
	// waiter exists after exec. Require a dedicated group before signalling.
	var status syscall.WaitStatus
	var pid int
	for {
		pid, e = syscall.Wait4(g.PID, &status, syscall.WNOHANG, nil)
		if e != syscall.EINTR {
			break
		}
	}
	if e != nil {
		return nil, badHandoff
	}
	h := &Handoff{Engine: g.Engine, Root: g.Root, Path: g.Path, Port: g.Port, PID: g.PID, Environment: g.Environment, TraceToken: wire.TraceToken}
	if pid == 0 {
		group, e := syscall.Getpgid(g.PID)
		if e != nil || group != g.PID {
			return nil, badHandoff
		}
		proc, e := os.FindProcess(g.PID)
		if e != nil {
			return nil, badHandoff
		}
		h.Done, h.Stop = supervise(g.PID, 10*time.Second, func() error { _, e := proc.Wait(); return e })
	}
	complete := false
	defer func() {
		if !complete {
			h.Close()
		}
	}()
	if wire.Listeners["model"] > 0 && wire.Listeners["model"] == wire.Listeners["trace"] {
		return nil, badHandoff
	}
	for name, n := range wire.Listeners {
		if name != "model" && name != "trace" || n == fd {
			return nil, badHandoff
		}
		ln, e := inheritedListener(n)
		if e != nil {
			return nil, e
		}
		if name == "model" {
			h.Model = ln
		} else {
			h.Trace = ln
		}
	}
	if g.Hermes != nil {
		lease := g.Hermes
		n := lease.ObserverFD
		if g.Engine != "hermes" || n < 3 || n == fd || n == wire.Listeners["model"] || n == wire.Listeners["trace"] || h.Model == nil {
			return nil, badHandoff
		}
		addr, e := syscall.Getsockname(n)
		sa, ok := addr.(*syscall.SockaddrUnix)
		if e != nil || !ok || sa.Name != lease.Observer || sa.Name == "" {
			return nil, badHandoff
		}
		syscall.CloseOnExec(n)
		file := os.NewFile(uintptr(n), "hermes-observer")
		packet, e := net.FilePacketConn(file)
		file.Close()
		if e != nil {
			return nil, badHandoff
		}
		sock, ok := packet.(*net.UnixConn)
		if !ok || sock.LocalAddr().Network() != "unixgram" {
			packet.Close()
			return nil, badHandoff
		}
		lease.ObserverFD = 0
		h.Observer = sock
		h.Hermes = lease
	}
	if h.Trace != nil && !handoffToken.MatchString(h.TraceToken) {
		return nil, badHandoff
	}
	if pid != 0 {
		return nil, nil
	}
	complete = true
	return h, nil
}

// File.Fd may clear O_NONBLOCK on the shared open file description.
// Duplicate via RawConn so failed exec never strands an Accept or Read.
func duplicateSocket(conn syscall.Conn) (int, error) {
	raw, err := conn.SyscallConn()
	if err != nil {
		return -1, err
	}
	var dup int
	var dupErr error
	if err = raw.Control(func(fd uintptr) { dup, dupErr = unix.FcntlInt(fd, unix.F_DUPFD_CLOEXEC, 3) }); err != nil {
		return -1, err
	}
	return dup, dupErr
}

// Export duplicates only loopback listeners and the Hermes observer. On exec failure, close only
// these temporary descriptors, leaving the original servers operational.
func (h *Handoff) Export(sandbox string) (string, func(), error) {
	if sandbox == "" || h.Model == nil || h.PID <= 1 {
		return "", nil, badHandoff
	}
	file, err := os.CreateTemp("", "gateway-transfer-")
	if err != nil {
		return "", nil, err
	}
	fds := []int{int(file.Fd())}
	release := func() {
		file.Close()
		for _, fd := range fds[1:] {
			unix.Close(fd)
		}
		fds = fds[:1]
	}
	ready := false
	defer func() {
		if !ready {
			release()
		}
	}()
	if err = os.Remove(file.Name()); err != nil {
		return "", nil, err
	}
	listeners := map[string]int{}
	for name, ln := range map[string]net.Listener{"model": h.Model, "trace": h.Trace} {
		if ln == nil {
			continue
		}
		tcp, ok := ln.(*net.TCPListener)
		if !ok || !tcp.Addr().(*net.TCPAddr).IP.Equal(net.IPv4(127, 0, 0, 1)) {
			return "", nil, badHandoff
		}
		dup, e := duplicateSocket(tcp)
		if e != nil {
			return "", nil, e
		}
		fds = append(fds, dup)
		listeners[name] = dup
	}
	// Python binds the diagnostic socket even without an installed plugin.
	token := h.TraceToken
	if h.Trace == nil {
		var secret [32]byte
		if _, err = rand.Read(secret[:]); err != nil {
			return "", nil, err
		}
		token = hex.EncodeToString(secret[:])
	}
	if !handoffToken.MatchString(token) {
		return "", nil, badHandoff
	}
	payload := map[string]any{"owner": os.Getpid(), "sandbox": sandbox, "listeners": listeners, "trace_token": token, "gateway": map[string]any{"pid": h.PID, "root": h.Root, "path": h.Path, "port": h.Port, "environment": h.Environment, "skills": [][]string{}}}
	if h.Engine == "hermes" {
		if h.Hermes == nil || h.Observer == nil || h.Observer.LocalAddr().String() != h.Hermes.Observer {
			return "", nil, badHandoff
		}
		dup, e := duplicateSocket(h.Observer)
		if e != nil {
			return "", nil, e
		}
		fds = append(fds, dup)
		lease := *h.Hermes
		lease.ObserverFD = dup
		payload["gateway"] = map[string]any{"engine": "hermes", "pid": h.PID, "root": h.Root, "path": h.Path, "go_hermes_v1": lease}
	}
	if err = json.NewEncoder(file).Encode(payload); err != nil {
		return "", nil, err
	}
	if _, err = file.Seek(0, 0); err != nil {
		return "", nil, err
	}
	for _, fd := range fds {
		if fd < 3 {
			return "", nil, badHandoff
		}
		if _, err = unix.FcntlInt(uintptr(fd), unix.F_SETFD, 0); err != nil {
			return "", nil, err
		}
	}
	ready = true
	return handoffFD + "=" + strconv.Itoa(int(file.Fd())), release, nil
}
