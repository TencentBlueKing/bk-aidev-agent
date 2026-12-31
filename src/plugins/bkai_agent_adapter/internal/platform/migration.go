package platform

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"syscall"

	"aidev/adapter/internal/isolation"
	"golang.org/x/sys/unix"
)

// Compare both trees before changing permissions. The freshly rendered tree
// supplies modes, never the previous engine. Ignore unmanaged workspace data.
func restoreSnapshotModes(stage, final, engine string, linked bool) error {
	for _, apply := range []bool{false, true} {
		left, e := volumeDir(stage)
		if e != nil {
			return e
		}
		right, e := volumeDir(final)
		if e != nil {
			left.Close()
			return e
		}
		e = restoreEntry(left, right, ".", engine, linked, apply)
		left.Close()
		right.Close()
		if e != nil {
			return e
		}
	}
	return nil
}
func restoreEntry(src, dst *os.File, rel, engine string, linked, apply bool) error {
	a, e := src.Stat()
	if e != nil {
		return e
	}
	b, e := dst.Stat()
	if e != nil || a.IsDir() != b.IsDir() || isolation.CheckOwner(b) != nil || b.Mode().Perm()&0002 != 0 {
		return isolation.ErrMigration
	}
	if !a.IsDir() {
		if !a.Mode().IsRegular() || !b.Mode().IsRegular() || b.Sys().(*syscall.Stat_t).Nlink != 1 {
			return isolation.ErrMigration
		}
		if !linked || rel != "mcp.json" {
			if b.Size() != a.Size() {
				return invalid
			}
			x, e := io.ReadAll(src)
			if e != nil {
				return e
			}
			y, e := io.ReadAll(io.LimitReader(dst, a.Size()+1))
			if e != nil || !bytes.Equal(x, y) {
				return invalid
			}
		}
	} else {
		names, e := src.ReadDir(-1)
		if e != nil {
			return e
		}
		existing, e := dst.ReadDir(-1)
		if e != nil {
			return e
		}
		expected := map[string]bool{}
		for _, item := range names {
			key := item.Name()
			child := filepath.Join(rel, key)
			if !managed(child, engine) {
				continue
			}
			expected[key] = true
			l, e := volumeEntry(src, key, item.IsDir())
			if e != nil {
				return e
			}
			r, e := volumeEntry(dst, key, item.IsDir())
			if e == nil {
				e = restoreEntry(l, r, child, engine, linked, apply)
				r.Close()
			}
			l.Close()
			if e != nil {
				return e
			}
		}
		for _, item := range existing {
			if managed(filepath.Join(rel, item.Name()), engine) && !expected[item.Name()] {
				return invalid
			}
		}
	}
	if !apply {
		return nil
	}
	if e = isolation.Reclaim(dst, a.IsDir(), a.Mode().Perm()); e != nil {
		return e
	}
	if b.Mode() != a.Mode() {
		return dst.Chmod(a.Mode().Perm())
	}
	return nil
}

// Check both publication roots before any lock file, owner or snapshot is
// changed. Reclaim repeats the writer check under the respective file lock.
func (c Config) PrepareMigration(in *isolation.Handoff) error {
	if !isolation.Active() {
		return nil
	}
	uid, e := isolation.EngineUID()
	if e != nil {
		return e
	}
	roots := []string{c.Root}
	if c.Mounted {
		root, _, err := c.publicationRoot()
		if err != nil {
			return err
		}
		roots = append(roots, root)
	}
	cross := false
	var journal *os.File
	for _, root := range roots {
		dir, err := volumeDir(root)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return isolation.ErrMigration
		}
		defer dir.Close()
		names := []string{".", ".sync.lock", "owner.json"}
		if root == c.Root {
			names = append(names, "journal")
		}
		if target, err := os.Readlink(filepath.Join(root, "current")); err == nil && mountedRevision.MatchString(target) {
			names = append(names, target)
		}
		for _, name := range names {
			file, err := volumeEntry(dir, name, name == "." || name == "journal" || mountedRevision.MatchString(name))
			if os.IsNotExist(err) {
				continue
			}
			if err != nil {
				return isolation.ErrMigration
			}
			st, err := file.Stat()
			if err == nil && name == "owner.json" {
				var saved struct{ Identity string }
				raw, readErr := io.ReadAll(io.LimitReader(file, 4097))
				if readErr != nil || len(raw) > 4096 || json.Unmarshal(raw, &saved) != nil || saved.Identity != c.Identity() {
					err = isolation.ErrMigration
				}
			}
			if name == "journal" && err == nil {
				journal = file
				defer file.Close()
				// Do not open and close live SQLite files: that can release POSIX locks.
				for _, leaf := range []string{".journal.lock", "events.sqlite3", "events.sqlite3-wal", "events.sqlite3-shm", "events.sqlite3-journal"} {
					var stat unix.Stat_t
					e := unix.Fstatat(int(file.Fd()), leaf, &stat, unix.AT_SYMLINK_NOFOLLOW)
					if e == unix.ENOENT {
						continue
					}
					if e != nil || stat.Mode&unix.S_IFMT != unix.S_IFREG || stat.Nlink != 1 || stat.Uid != 0 && stat.Uid != uid {
						return isolation.ErrMigration
					}
					cross = cross || stat.Uid != 0
				}
			} else {
				file.Close()
			}
			if err != nil || !st.IsDir() && st.Sys().(*syscall.Stat_t).Nlink != 1 {
				return isolation.ErrMigration
			}
			owner := st.Sys().(*syscall.Stat_t).Uid
			if owner != 0 && owner != uid {
				return isolation.ErrMigration
			}
			cross = cross || owner != 0
		}
	}
	if cross {
		if journal != nil {
			l, e := volumeEntry(journal, ".journal.lock", false)
			if e == nil {
				defer l.Close()
				if syscall.Flock(int(l.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
					return isolation.ErrMigration
				}
			} else if !os.IsNotExist(e) {
				return isolation.ErrMigration
			}
		}
		// ReceiveHandoff has already established direct parentage and group ownership.
		in.Close()
		if in != nil && in.PID > 1 && syscall.Kill(-in.PID, 0) != syscall.ESRCH {
			return isolation.ErrMigration
		}
		return isolation.RequireDrained()
	}
	return nil
}
