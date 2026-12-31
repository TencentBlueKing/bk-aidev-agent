package platform

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

// All lookups below the volume are relative to pinned directory descriptors.
// Never resolve a symlink in the engine-visible tree, including ancestors.
func volumeEntry(parent *os.File, name string, dir bool) (*os.File, error) {
	flags := unix.O_RDONLY | unix.O_CLOEXEC | unix.O_NOFOLLOW | unix.O_NONBLOCK
	if dir {
		flags |= unix.O_DIRECTORY
	}
	fd, err := unix.Openat(int(parent.Fd()), name, flags, 0)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), filepath.Join(parent.Name(), name))
	st, err := f.Stat()
	if err != nil || (dir && !st.IsDir()) || (!dir && !st.Mode().IsRegular()) {
		f.Close()
		return nil, invalid
	}
	return f, nil
}
func volumeDir(path string) (*os.File, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return nil, invalid
	}
	f, err := os.Open("/")
	if err != nil {
		return nil, err
	}
	for _, part := range strings.Split(strings.TrimPrefix(path, "/"), "/") {
		next, e := volumeEntry(f, part, true)
		f.Close()
		if e != nil {
			return nil, e
		}
		f = next
	}
	return f, nil
}
func volumeText(dir *os.File, name string, limit int64) (string, error) {
	f, err := volumeEntry(dir, name, false)
	if err != nil {
		return "", err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil || int64(len(b)) > limit || !utf8.Valid(b) {
		return "", invalid
	}
	return string(bytes.TrimSpace(b)), nil
}

func volumeVersion(root, code string) (string, error) {
	markers, err := volumeDir(filepath.Join(root, ".skill-versions"))
	if errors.Is(err, os.ErrNotExist) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	defer markers.Close()
	value, err := volumeText(markers, code, 4096)
	if errors.Is(err, os.ErrNotExist) {
		return "", nil
	}
	return value, err
}

func copyResource(ctx context.Context, from *os.File, to string, remaining *int64, depth int) error {
	if depth > 64 {
		return invalid
	}
	if err := os.Mkdir(to, 0700); err != nil {
		return err
	}
	for {
		entries, err := from.ReadDir(128)
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
		for _, entry := range entries {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			if !utf8.ValidString(entry.Name()) || !(entry.IsDir() || entry.Type().IsRegular()) {
				return invalid
			}
			f, e := volumeEntry(from, entry.Name(), entry.IsDir())
			if e != nil {
				return e
			}
			dst := filepath.Join(to, entry.Name())
			if entry.IsDir() {
				e = copyResource(ctx, f, dst, remaining, depth+1)
			} else {
				e = copyResourceFile(f, dst, remaining)
			}
			f.Close()
			if e != nil {
				return e
			}
		}
	}
}

func copyResourceFile(f *os.File, dst string, remaining *int64) error {
	st, err := f.Stat()
	if err != nil || st.Size() > *remaining {
		return invalid
	}
	out, err := os.OpenFile(dst, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600|st.Mode().Perm()&0100)
	if err != nil {
		return err
	}
	n, err := io.Copy(out, io.LimitReader(f, *remaining+1))
	closeErr := out.Close()
	*remaining -= n
	if err != nil || n != st.Size() || *remaining < 0 {
		return invalid
	}
	return closeErr
}

func volumeSkill(ctx context.Context, root, dest, code, pin string) (string, bool, error) {
	if !namePattern.MatchString(code) {
		return "", false, invalid
	}
	for _, delay := range []time.Duration{0, 100 * time.Millisecond, 300 * time.Millisecond} {
		if delay > 0 {
			select {
			case <-ctx.Done():
				return "", false, ctx.Err()
			case <-time.After(delay):
			}
		}
		if err := ctx.Err(); err != nil {
			return "", false, err
		}
		source, err := volumeDir(filepath.Join(root, "skills", code))
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return "", false, err
		}
		manifest, err := volumeText(source, "SKILL.md", 400<<20)
		if errors.Is(err, os.ErrNotExist) || err == nil && manifest == "" {
			source.Close()
			continue
		}
		if err != nil {
			source.Close()
			return "", false, err
		}
		version, err := volumeVersion(root, code)
		if err != nil {
			source.Close()
			return "", false, err
		}
		if pin != "" && version != pin {
			source.Close()
			continue
		}
		remaining := int64(400 << 20)
		err = copyResource(ctx, source, dest, &remaining, 0)
		source.Close()
		if err != nil {
			return "", false, err
		}
		copied, err := os.ReadFile(filepath.Join(dest, "SKILL.md"))
		if err != nil || string(bytes.TrimSpace(copied)) != manifest {
			return "", false, invalid
		}
		latest, err := volumeVersion(root, code)
		if err != nil || latest != version {
			return "", false, invalid
		}
		return version, true, nil
	}
	return "", false, nil
}
