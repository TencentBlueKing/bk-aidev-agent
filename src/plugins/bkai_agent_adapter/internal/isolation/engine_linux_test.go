package isolation

import (
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
)

func TestLinuxEngineBoundary(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires root inside isolated Linux test container")
	}
	t.Setenv("AIDEV_ENGINE_UID", "12345")
	t.Setenv("AIDEV_ENGINE_GID", "12346")
	if err := Harden(); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	if err := Traversable(filepath.Dir(dir)); err != nil {
		t.Fatal(err)
	}
	if err := Traversable(dir); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(dir, "home"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := Writable(filepath.Join(dir, "home")); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"config", "ticket"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("test"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err := ReadOnly(filepath.Join(dir, "config")); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command("/bin/sh", "-ec", `
 test "$(id -u)" = 12345
 test "$(id -g)" = 12346
 test "$(id -G)" = 12346
 grep -q '^NoNewPrivs:[[:space:]]*1' /proc/self/status
 test -r config && test ! -w config && test ! -r ticket && test ! -w .
 touch home/file
 test -z "$CHANNEL_RUNNER_TICKET"
 `)
	cmd.Dir = dir
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	if err := Restrict(cmd); err != nil {
		t.Fatal(err)
	}
	if err := cmd.Run(); err != nil {
		t.Fatal(err)
	}
}
func TestLinuxExistingVolumeAndUploads(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated root")
	}
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	t.Setenv("AIDEV_ENGINE_GID", "1000")
	root := t.TempDir()
	must := func(e error) {
		if e != nil {
			t.Fatal(e)
		}
	}
	must(os.Chown(root, 1000, 1000))
	must(os.Chmod(root, 0775))
	must(PrepareVolumeParent(root))
	must(Traversable(root))
	files := filepath.Join(root, "files")
	must(os.Mkdir(files, 0700))
	outside := filepath.Join(root, "ticket")
	must(os.WriteFile(outside, []byte("private"), 0600))
	must(os.Symlink(outside, filepath.Join(files, "link")))
	file := filepath.Join(files, "upload")
	must(os.WriteFile(file, []byte("test"), 0600))
	must(GrantAttachments(root))
	st, e := os.Stat(file)
	must(e)
	if st.Sys().(*syscall.Stat_t).Uid != 1000 {
		t.Fatal("upload owner")
	}
	must(os.Link(outside, filepath.Join(files, "hard")))
	if GrantAttachments(root) == nil {
		t.Fatal("accepted hardlink")
	}
	st, e = os.Stat(outside)
	must(e)
	if st.Sys().(*syscall.Stat_t).Uid != 0 {
		t.Fatal("crossed session")
	}
}

func TestLinuxReadOnlyRejectsOnlyAfterLink(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires isolated root")
	}
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	dir := t.TempDir()
	path := filepath.Join(dir, "config")
	if err := os.WriteFile(path, []byte("test"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := ReadOnly(path); err != nil {
		t.Fatal("single-link control failed", err)
	}
	if err := os.Chmod(path, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(path, filepath.Join(dir, "alias")); err != nil {
		t.Fatal(err)
	}
	if ReadOnly(path) == nil {
		t.Fatal("accepted a root-owned hard link")
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm() != 0600 || info.Sys().(*syscall.Stat_t).Nlink != 2 {
		t.Fatal("modified linked file")
	}
}

func TestLinuxReclaimThenPublish(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires root")
	}
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	dir := t.TempDir()
	d, err := os.Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer d.Close()
	if d.Chown(1000, 1000) != nil || d.Chmod(0775) != nil || Reclaim(d, true, 0700) != nil {
		t.Fatal("reclaim")
	}
	if PublishedDir(dir) != nil || Reclaim(d, true, 0700) != nil {
		t.Fatal("relock")
	}
	st, e := d.Stat()
	if e != nil || st.Mode().Perm() != 0755 || st.Sys().(*syscall.Stat_t).Uid != 0 {
		t.Fatal("unreadable publication")
	}
	files := filepath.Join(dir, "files")
	if os.Mkdir(files, 0755) != nil || syscall.Mkfifo(filepath.Join(files, "pipe"), 0600) != nil || GrantAttachments(dir) != nil {
		t.Fatal("special attachment")
	}
}
