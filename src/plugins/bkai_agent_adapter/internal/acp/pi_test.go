package acp

import (
	"os"
	"path/filepath"
	"testing"
)

func TestPiSessionPaths(t *testing.T) {
	root, e := filepath.EvalSymlinks(t.TempDir())
	if e != nil {
		t.Fatal(e)
	}
	dir := piSessions(root)
	if e = os.MkdirAll(dir, 0700); e != nil {
		t.Fatal(e)
	}
	file := filepath.Join(dir, "new.jsonl")
	if ExistingPiSession(root, file) || !validPiFile(root, file, false) {
		t.Fatal("initial file policy")
	}
	if e = os.WriteFile(file, []byte("test"), 0600); e != nil {
		t.Fatal(e)
	}
	if !ExistingPiSession(root, file) {
		t.Fatal("existing session rejected")
	}
	alias := filepath.Join(root, "alias")
	if e = os.Symlink(root, alias); e != nil {
		t.Fatal(e)
	}
	if ExistingPiSession(alias, filepath.Join(piSessions(alias), "new.jsonl")) {
		t.Fatal("symlinked root")
	}
	link := filepath.Join(dir, "link")
	if e = os.Symlink(dir, link); e != nil {
		t.Fatal(e)
	}
	if e = os.Symlink(file, file+".symlink"); e != nil {
		t.Fatal(e)
	}
	for _, path := range []string{dir, dir + "/../sessions/new.jsonl", filepath.Join(link, "new.jsonl"), file + ".symlink", filepath.Join(root, "other.jsonl")} {
		if validPiFile(root, path, false) {
			t.Fatal("accepted unsafe session")
		}
	}
	if e = os.Link(file, file+".hard"); e != nil {
		t.Fatal(e)
	}
	if ExistingPiSession(root, file) {
		t.Fatal("accepted hard link")
	}
}
