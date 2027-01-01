package isolation

import (
	"errors"
	"os"
	"strconv"
	"strings"
	"syscall"
)

// ErrMigration is safe to print. Never report local paths or process details.
var ErrMigration = errors.New("UID migration blocked: preserve the volume, verify ownership and stop old sandbox writers before retrying")

// A previously opened writable descriptor survives chown. Only the supervised
// inherited group may be stopped. Unknown processes block migration, even
// when their command line resembles an engine.
func RequireDrained() error {
	id, e := current()
	if e != nil {
		return ErrMigration
	}
	entries, e := os.ReadDir("/proc")
	if e != nil {
		return ErrMigration
	}
	for _, entry := range entries {
		if _, e := strconv.Atoi(entry.Name()); e != nil {
			continue
		}
		data, e := os.ReadFile("/proc/" + entry.Name() + "/status")
		if os.IsNotExist(e) {
			continue
		}
		if e != nil {
			return ErrMigration
		}
		_, rest, ok := strings.Cut(string(data), "\nUid:")
		row, _, _ := strings.Cut(rest, "\n")
		ids := strings.Fields(row)
		if !ok || len(ids) != 4 {
			return ErrMigration
		}
		for _, v := range ids {
			if v == strconv.FormatUint(uint64(id.UID), 10) {
				return ErrMigration
			}
		}
	}
	return nil
}

func CheckOwner(st os.FileInfo) error {
	uid := st.Sys().(*syscall.Stat_t).Uid
	if uid == uint32(os.Geteuid()) {
		return nil
	}
	id, e := current()
	if e != nil || uid != id.UID {
		return ErrMigration
	}
	return RequireDrained()
}
