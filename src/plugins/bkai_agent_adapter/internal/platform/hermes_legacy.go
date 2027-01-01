package platform

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"aidev/adapter/internal/isolation"
	"golang.org/x/sys/unix"
)

const legacyLedger = ".aidev-managed-skills.json"

// Match the block sequence written by yaml.safe_dump(sort_keys=False).
// Other YAML styles are not proof that this is an Adapter-owned profile.
func hasLegacyObserver(cfg string) bool {
	plugins, enabled := false, false
	for _, line := range strings.Split(cfg, "\n") {
		if !strings.HasPrefix(line, " ") {
			plugins = line == "plugins:"
			enabled = false
			continue
		}
		if !plugins {
			continue
		}
		if line == "  enabled:" {
			enabled = true
			continue
		}
		if !strings.HasPrefix(line, "  - ") {
			enabled = false
			continue
		}
		if enabled && line == "  - aidev-observe" {
			return true
		}
	}
	return false
}

// Bind an interrupted pre-ledger migration to the same config inode and
// contents. A completed backup can never be used to claim another home.
func migrationName(home *os.File) (string, error) {
	cfg, err := volumeText(home, "config.yaml", 1<<20)
	if err != nil {
		return "", err
	}
	var st unix.Stat_t
	if err = unix.Fstatat(int(home.Fd()), "config.yaml", &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return "", err
	}
	return fmt.Sprintf(".aidev-python-%x-%x", st.Ino, sha256.Sum256([]byte(cfg))), nil
}
func pendingArchive(home *os.File) (*os.File, error) {
	name, e := migrationName(home)
	if e != nil {
		return nil, e
	}
	b, e := volumeEntry(home, name, true)
	if e != nil {
		return nil, e
	}
	st, e := b.Stat()
	var existing unix.Stat_t
	if e != nil || st.Mode().Perm() != 0700 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) || unix.Fstatat(int(b.Fd()), "config.yaml", &existing, unix.AT_SYMLINK_NOFOLLOW) != unix.ENOENT {
		b.Close()
		return nil, invalid
	}
	return b, nil
}

// Pre-ledger homes have no ownership information for individual skills.
// Recognize only profiles with the shipped observer and its configuration.
// Never infer ownership from a gateway PID, an arbitrary YAML file or a
// matching directory name. No Python code or YAML tags are evaluated.
func preLedgerHome(home *os.File) (bool, error) {
	cfg, err := volumeText(home, "config.yaml", 1<<20)
	if err != nil || !hasLegacyObserver(cfg) {
		return false, nil
	}
	plugins, err := volumeEntry(home, "plugins", true)
	if err != nil {
		return false, invalid
	}
	defer plugins.Close()
	for _, plugin := range []struct {
		name     string
		source   string
		previous string
	}{
		// Digests of the whitespace-trimmed Python sources shipped before the
		// affinity and positional-argument changes (41793bce and 53090e55).
		{"aidev-observe", legacyObserverDigest, "b9dd2096204e5bf14d05b8ef7715982f1f08b95e68874b3ec6dd4c22f88155fa"},
		{"aidev-runtime", legacyBuiltinDigest, "f8c423e9374cecbe0863815b91b7fdae02bdaacf6670cf4daab6c40c3aea2bbb"},
	} {
		dir, err := volumeEntry(plugins, plugin.name, true)
		if os.IsNotExist(err) {
			// The observer is moved immediately before config.yaml. After a
			// crash, verify its archived source under the same ownership rules.
			backup, e := pendingArchive(home)
			if e == nil {
				dir, err = volumeEntry(backup, "plugins-"+plugin.name, true)
				backup.Close()
			}
			if os.IsNotExist(err) && plugin.name == "aidev-runtime" {
				continue
			}
		}
		if err != nil {
			return false, invalid
		}
		source, err := volumeText(dir, "__init__.py", 1<<20)
		dir.Close()
		if err != nil {
			return false, invalid
		}
		digest := sha256.Sum256([]byte(source))
		if hex.EncodeToString(digest[:]) != plugin.source && hex.EncodeToString(digest[:]) != plugin.previous {
			return false, invalid
		}
	}
	var st unix.Stat_t
	if err := unix.Fstatat(int(home.Fd()), ".aidev-pre-manifest-skills", &st, unix.AT_SYMLINK_NOFOLLOW); err != unix.ENOENT {
		return false, invalid
	}
	return true, nil
}

// Python installed real files in the mutable home. A valid ledger identifies
// its managed skills. A recognized older profile retains the whole tree.
// Move the ledger last so an interrupted move can resume from the remaining
// entries. Keep originals on the same volume for downgrade and inspection.
func (h *hermesHome) archivePythonHome() error {
	raw, e := volumeText(h.lock, legacyLedger, 1<<20)
	var skills []string
	preLedger := os.IsNotExist(e)
	if preLedger {
		eligible, err := preLedgerHome(h.lock)
		if err != nil || !eligible {
			return err
		}
	} else if e != nil || json.Unmarshal([]byte(raw), &skills) != nil || skills == nil {
		return invalid
	}
	uid, e := isolation.EngineUID()
	if e != nil {
		return e
	}
	seen := map[string]bool{}
	for _, name := range skills {
		if len(name) > 248 || name == "" || name == "." || name == ".." || filepath.Base(name) != name || strings.ContainsAny(name, "\\\x00") || seen[name] {
			return invalid
		}
		seen[name] = true
	}
	type entry struct {
		parent     *os.File
		name, dest string
		info       os.FileInfo
	}
	var moves []entry
	check := func(parent *os.File, name, dest string, dir bool) error {
		f, err := volumeEntry(parent, name, dir)
		if os.IsNotExist(err) && name != legacyLedger {
			return nil
		}
		if err != nil {
			return invalid
		}
		defer f.Close()
		st, err := f.Stat()
		if err != nil {
			return err
		}
		sys := st.Sys().(*syscall.Stat_t)
		if (sys.Uid != uid && sys.Uid != uint32(os.Geteuid())) || !dir && sys.Nlink != 1 {
			return invalid
		}
		moves = append(moves, entry{parent, name, dest, st})
		return nil
	}
	if preLedger {
		if e = check(h.lock, "skills", ".aidev-pre-manifest-skills", true); e != nil {
			return e
		}
	}
	if e = check(h.lock, "SOUL.md", "SOUL.md", false); e != nil {
		return e
	}
	for _, group := range []struct {
		dir   string
		names []string
	}{{"skills", skills}, {"plugins", []string{"aidev-runtime", "aidev-observe"}}} {
		if len(group.names) == 0 {
			continue
		}
		d, err := volumeEntry(h.lock, group.dir, true)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return err
		}
		defer d.Close()
		for _, name := range group.names {
			if e = check(d, name, group.dir+"-"+name, true); e != nil {
				return e
			}
		}
	}
	if e = check(h.lock, "config.yaml", "config.yaml", false); e != nil {
		return e
	}
	if !preLedger {
		if e = check(h.lock, legacyLedger, legacyLedger, false); e != nil {
			return e
		}
	}
	suffix, e := nonce()
	if e != nil {
		return e
	}
	name := ".aidev-python-" + suffix
	if preLedger {
		name, e = migrationName(h.lock)
		if e != nil {
			return e
		}
	}
	if e = unix.Mkdirat(int(h.lock.Fd()), name, 0700); e != nil && !(preLedger && e == unix.EEXIST) {
		return e
	}
	var backup *os.File
	if preLedger {
		backup, e = pendingArchive(h.lock)
	} else {
		backup, e = volumeEntry(h.lock, name, true)
	}
	if e != nil {
		return e
	}
	defer backup.Close()
	st, e := backup.Stat()
	if e != nil || st.Mode().Perm() != 0700 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) {
		return invalid
	}
	for _, m := range moves {
		var st unix.Stat_t
		if unix.Fstatat(int(backup.Fd()), m.dest, &st, unix.AT_SYMLINK_NOFOLLOW) != unix.ENOENT {
			return invalid
		}
	}
	for _, m := range moves {
		f, err := volumeEntry(m.parent, m.name, m.info.IsDir())
		if err != nil {
			return err
		}
		current, err := f.Stat()
		f.Close()
		if err != nil || !os.SameFile(current, m.info) {
			return invalid
		}
		if err = unix.Renameat(int(m.parent.Fd()), m.name, int(backup.Fd()), m.dest); err != nil {
			return err
		}
	}
	return nil
}

var legacyObserverDigest = "0238cef485f6b435e86d8ca085b11775d1608bab07c69ba1e2022a394f291b09"
var legacyBuiltinDigest = "709155599ad855d1ec9d2edf61a99f0169bb3f5a8417e91f69c994026838d7f9"
