package platform

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"

	"aidev/adapter/internal/isolation"
)

var mountedRevision = regexp.MustCompile("^[a-f0-9]{64}$")

// Old images provide one absolute link, even before the first publication.
// Never resolve a user-selected destination or create a missing image root.
func (c Config) publicationRoot() (string, bool, error) {
	agent := c.AgentDir()
	st, err := os.Lstat(agent)
	if os.IsNotExist(err) || err == nil && st.IsDir() {
		return agent, false, nil
	}
	if err != nil || c.Engine != "openclaw" || c.Ephemeral || st.Mode()&os.ModeSymlink == 0 {
		return "", false, invalid
	}
	root := c.mount(".agent-config")
	target, err := os.Readlink(agent)
	if err != nil || target != filepath.Join(root, "current") || root == filepath.Clean(c.Root) {
		return "", false, invalid
	}
	dir, err := volumeDir(root)
	if err != nil {
		return "", false, invalid
	}
	dir.Close()
	return root, true, nil
}

// Keep the private snapshot separate from the read-only tree seen by the
// engine. Both current links are protected by their respective sync locks.
func (c Config) publishLinked(root, stage, revision string) error {
	if !mountedRevision.MatchString(revision) {
		return invalid
	}
	current := filepath.Join(root, "current")
	previous, err := os.Readlink(current)
	if !os.IsNotExist(err) && (err != nil || !mountedRevision.MatchString(previous)) {
		return invalid
	}
	if previous != "" {
		st, e := os.Lstat(filepath.Join(root, previous))
		if e != nil || !st.IsDir() {
			return invalid
		}
	}
	if err = isolation.PublishedDir(stage); err != nil {
		return err
	}
	final := filepath.Join(root, revision)
	if _, err = os.Lstat(final); os.IsNotExist(err) {
		err = os.Rename(stage, final)
	} else if err == nil {
		err = verifyTree(stage, final, "openclaw", true)
		if err == nil {
			err = os.Rename(filepath.Join(stage, "mcp.json"), filepath.Join(final, "mcp.json"))
		}
	}
	if err != nil {
		return err
	}
	if actual, linked, e := c.publicationRoot(); e != nil || !linked || actual != root {
		return invalid
	}
	dir, err := volumeDir(root)
	if err != nil {
		return err
	}
	defer dir.Close()
	if err = activate(root, revision); err != nil {
		return err
	}
	if err = dir.Sync(); err == nil {
		err = activate(c.Root, revision)
	}
	if err == nil {
		return nil
	}
	var restore error
	if previous == "" {
		restore = os.Remove(current)
	} else {
		restore = activate(root, previous)
	}
	if restore != nil || dir.Sync() != nil {
		return errors.New("linked configuration rollback incomplete")
	}
	return err
}
