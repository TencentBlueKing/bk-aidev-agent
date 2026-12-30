//go:build handoffinterop

package entry

import (
	"os"
	"testing"
)

// The parent independently verifies PID and version against the offline wheel.
func TestPythonRollbackProbe(t *testing.T) {
	const probe = `
import os, sys
from pathlib import Path
from aidev_agent_adapter import cli
from aidev_agent_adapter.services.upgrade import CURRENT_VERSION

assert Path(cli.__file__).resolve().is_relative_to(Path(os.environ["TEST_STAGE"]).resolve())
assert sys.argv[1:] == ["serve", "--runner"]
print(os.getpid(), CURRENT_VERSION)
`
	t.Fatal(execPython(os.Getenv("TEST_PYTHON"), os.Getenv("TEST_STAGE"), os.Environ(), probe))
}
