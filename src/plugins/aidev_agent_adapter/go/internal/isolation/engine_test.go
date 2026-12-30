package isolation

import (
	"os"
	"path/filepath"
	"testing"
)

func TestInvalidIdentity(t *testing.T) {
	for _, pair := range [][2]string{{"0", "1"}, {"1", "0"}, {"-1", "1"}, {"4294967295", "1"}, {"1", "4294967296"}, {" ", ""}, {"1", "abc"}} {
		if _, err := parse(pair[0], pair[1]); err == nil {
			t.Fatal("accepted unsafe identity")
		}
	}
	if id, err := parse(" 1001 ", ""); err != nil || id.UID != 1001 || id.GID != 1001 {
		t.Fatal("gid default")
	}
}
func TestReadOnlyRejectsLinkedTargets(t *testing.T) {
	t.Setenv("AIDEV_ENGINE_UID", "1000")
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(root, "target")
	if err = os.WriteFile(target, []byte("private"), 0600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(root, "link")
	if err = os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	if ReadOnly(link) == nil {
		t.Fatal("followed symlink")
	}
	if err = os.Link(target, filepath.Join(root, "other")); err != nil {
		t.Fatal(err)
	}
	if ReadOnly(target) == nil {
		t.Fatal("changed hardlink")
	}
	info, err := os.Stat(target)
	if err != nil || info.Mode().Perm() != 0600 {
		t.Fatal("changed target")
	}
}
