// Package isolation owns the sandbox privilege boundary. Authority comes
// from the image environment, never the per-engine environment or profile.
package isolation

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"
)

var invalid = errors.New("invalid engine isolation")

type Identity struct{ UID, GID uint32 }

func parse(uid, gid string) (Identity, error) {
	uid = strings.TrimSpace(uid)
	gid = strings.TrimSpace(gid)
	if gid == "" {
		gid = uid
	}
	u, err := strconv.ParseUint(uid, 10, 32)
	g, e := strconv.ParseUint(gid, 10, 32)
	if err != nil || e != nil || u == 0 || g == 0 || u >= 1<<32-1 || g >= 1<<32-1 {
		return Identity{}, invalid
	}
	return Identity{uint32(u), uint32(g)}, nil
}
func Active() bool { return os.Getenv("AIDEV_ENGINE_UID") != "" }
func current() (Identity, error) {
	if runtime.GOOS != "linux" || os.Geteuid() != 0 {
		return Identity{}, invalid
	}
	return parse(os.Getenv("AIDEV_ENGINE_UID"), os.Getenv("AIDEV_ENGINE_GID"))
}
func Check() error {
	if !Active() {
		return nil
	}
	if _, err := current(); err != nil {
		return err
	}
	st, err := os.Stat("/usr/bin/setpriv")
	if err != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0111 == 0 || st.Mode().Perm()&0022 != 0 || st.Sys().(*syscall.Stat_t).Uid != 0 {
		return invalid
	}
	return nil
}

// Drop uid, gid and supplementary groups in the forked child, before even
// the setpriv loader can observe environment supplied by the engine.
func Restrict(cmd *exec.Cmd) error {
	if !Active() {
		return nil
	}
	if err := Check(); err != nil {
		return err
	}
	id, err := current()
	if err != nil || !filepath.IsAbs(cmd.Path) {
		return invalid
	}
	if cmd.SysProcAttr == nil {
		cmd.SysProcAttr = &syscall.SysProcAttr{}
	}
	cmd.SysProcAttr.Credential = &syscall.Credential{Uid: id.UID, Gid: id.GID, Groups: []uint32{}}
	cmd.Args = append([]string{"/usr/bin/setpriv", "--no-new-privs", "--", cmd.Path}, cmd.Args[1:]...)
	cmd.Path = cmd.Args[0]
	return nil
}

// Traverse using descriptors and O_NOFOLLOW. Writable volumes can be
// reattached with existing data, so never recursively chown their contents.
// OpenDirectory pins each path component, including the volume ancestors.
func OpenDirectory(path string) (*os.File, error) { return open(path, true) }

func open(path string, dir bool) (*os.File, error) {
	if !filepath.IsAbs(path) || path == "/" || filepath.Clean(path) != path {
		return nil, invalid
	}
	fd, err := unix.Open("/", unix.O_RDONLY|unix.O_CLOEXEC|unix.O_DIRECTORY, 0)
	if err != nil {
		return nil, err
	}
	parts := strings.Split(path[1:], "/")
	for i, name := range parts {
		flags := unix.O_RDONLY | unix.O_CLOEXEC | unix.O_NOFOLLOW | unix.O_NONBLOCK
		if dir || i < len(parts)-1 {
			flags |= unix.O_DIRECTORY
		}
		next, e := unix.Openat(fd, name, flags, 0)
		unix.Close(fd)
		if e != nil {
			return nil, e
		}
		fd = next
	}
	return os.NewFile(uintptr(fd), path), nil
}
func Writable(path string) error {
	if !Active() {
		return nil
	}
	id, err := current()
	if err != nil {
		return err
	}
	f, err := open(path, true)
	if err != nil {
		return err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return err
	}
	owner := st.Sys().(*syscall.Stat_t).Uid
	if owner != 0 && owner != id.UID {
		return invalid
	}
	if err = f.Chmod(0700); err != nil {
		return err
	}
	return f.Chown(int(id.UID), int(id.GID))
}
func Traversable(path string) error {
	if !Active() {
		return nil
	}
	f, err := open(path, true)
	if err != nil {
		return err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil || st.Sys().(*syscall.Stat_t).Uid != 0 || st.Mode().Perm()&0022 != 0 {
		return invalid
	}
	if st.Mode().Perm()&0001 == 0 {
		return f.Chmod(st.Mode().Perm() | 0111)
	}
	return nil
}

// ReadOnly is only for a fresh Adapter-owned publication, never a user tree.
func ReadOnly(path string) error {
	if !Active() {
		return nil
	}
	return filepath.WalkDir(path, func(p string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.IsDir() && !d.Type().IsRegular() {
			return invalid
		}
		f, err := open(p, d.IsDir())
		if err != nil {
			return err
		}
		defer f.Close()
		st, err := f.Stat()
		if err != nil || st.Sys().(*syscall.Stat_t).Uid != 0 {
			return invalid
		}
		if st.IsDir() {
			return f.Chmod(0755)
		}
		if !st.Mode().IsRegular() || st.Sys().(*syscall.Stat_t).Nlink != 1 {
			return invalid
		}
		if st.Mode().Perm()&0100 != 0 {
			return f.Chmod(0755)
		}
		return f.Chmod(0644)
	})
}

// EngineUID identifies the owner expected for sockets created by the child.
func EngineUID() (uint32, error) {
	if !Active() {
		return uint32(os.Geteuid()), nil
	}
	id, err := current()
	return id.UID, err
}

// GrantSocket is only used in the adapter's private, non-writable proxy directory.
func GrantSocket(path string) error {
	if !Active() {
		return nil
	}
	id, err := current()
	if err != nil {
		return err
	}
	st, err := os.Lstat(path)
	if err != nil || st.Mode()&os.ModeSocket == 0 {
		return invalid
	}
	return os.Lchown(path, int(id.UID), int(id.GID))
}

// PrepareVolumeParent reclaims just the shared mount boundary. Never change
// ownership recursively on a user volume.
func PrepareVolumeParent(path string) error {
	if !Active() {
		return nil
	}
	id, err := current()
	if err != nil {
		return err
	}
	f, err := open(path, true)
	if err != nil {
		return err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return err
	}
	owner := st.Sys().(*syscall.Stat_t).Uid
	if owner != 0 && owner != id.UID || st.Mode().Perm()&0002 != 0 {
		return invalid
	}
	if owner != 0 {
		if err = f.Chown(0, 0); err != nil {
			return err
		}
	}
	mode := (st.Mode().Perm() & 0755) | 0711
	if mode == st.Mode().Perm() {
		return nil
	}
	return f.Chmod(mode)
}

// Only descend through pinned directories inside this session's files tree.
// A symlink or multi-link file must never grant access to another thread.
func GrantAttachments(session string) error {
	if !Active() {
		return nil
	}
	id, err := current()
	if err != nil {
		return err
	}
	root, err := open(session, true)
	if err != nil {
		return err
	}
	defer root.Close()
	return grantEntry(int(root.Fd()), "files", id, 0)
}
func grantEntry(parent int, name string, id Identity, depth int) error {
	if depth > 64 {
		return invalid
	}
	var before unix.Stat_t
	if err := unix.Fstatat(parent, name, &before, unix.AT_SYMLINK_NOFOLLOW); err == unix.ENOENT {
		return nil
	} else if err != nil {
		return err
	}
	kind := before.Mode & unix.S_IFMT
	if kind != unix.S_IFDIR && kind != unix.S_IFREG {
		return nil
	}
	flags := unix.O_RDONLY | unix.O_CLOEXEC | unix.O_NOFOLLOW | unix.O_NONBLOCK
	if depth == 0 {
		flags |= unix.O_DIRECTORY
	}
	fd, err := unix.Openat(parent, name, flags, 0)
	if err == unix.ENOENT || err == unix.ELOOP || err == unix.ENOTDIR {
		return nil
	}
	if err != nil {
		return err
	}
	f := os.NewFile(uintptr(fd), name)
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return err
	}
	stat := st.Sys().(*syscall.Stat_t)
	if stat.Uid != 0 && stat.Uid != id.UID {
		return invalid
	}
	mode := os.FileMode(0600)
	if st.IsDir() {
		mode = 0700
	} else if !st.Mode().IsRegular() || stat.Nlink != 1 {
		return invalid
	}
	if err = f.Chown(int(id.UID), int(id.GID)); err != nil {
		return err
	}
	if err = f.Chmod(mode); err != nil {
		return err
	}
	if !st.IsDir() {
		return nil
	}
	names, err := f.Readdirnames(-1)
	if err != nil {
		return err
	}
	for _, child := range names {
		if err = grantEntry(fd, child, id, depth+1); err != nil {
			return err
		}
	}
	return nil
}

// Reclaim only pinned Adapter-owned entries. Never traverse a user volume
// recursively or change the ownership of shared inodes.
func Reclaim(f *os.File, dir bool, mode os.FileMode) error {
	if !Active() {
		return nil
	}
	id, err := current()
	if err != nil {
		return err
	}
	st, err := f.Stat()
	if err != nil {
		return err
	}
	sys := st.Sys().(*syscall.Stat_t)
	if st.IsDir() != dir || !dir && (!st.Mode().IsRegular() || sys.Nlink != 1) || sys.Uid != 0 && sys.Uid != id.UID || st.Mode().Perm()&0002 != 0 {
		return invalid
	}
	// Locking an already published root must preserve engine traversal.
	if dir && mode == 0700 && sys.Uid == 0 && st.Mode().Perm()&0022 == 0 && st.Mode()&os.ModeSetgid == 0 {
		return nil
	}
	if sys.Uid != 0 {
		if err = CheckOwner(st); err != nil {
			return err
		}
		if err = f.Chown(0, 0); err != nil {
			return err
		}
	}
	if st.Mode().Perm() == mode && st.Mode()&os.ModeSetgid == 0 {
		return nil
	}
	return f.Chmod(mode)
}
func PublishedDir(path string) error {
	if !Active() {
		return nil
	}
	f, e := open(path, true)
	if e != nil {
		return e
	}
	defer f.Close()
	return Reclaim(f, true, 0755)
}
func AssignEngine(f *os.File) error {
	id, e := current()
	if e != nil {
		return e
	}
	return f.Chown(int(id.UID), int(id.GID))
}
