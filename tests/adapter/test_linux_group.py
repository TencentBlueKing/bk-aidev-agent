"""仅在隔离的 Linux 容器运行，所有子进程都由测试创建。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == "linux" and os.getenv("ADAPTER_ISOLATED_TEST") == "1", "requires isolated Linux")
class GroupTest(unittest.TestCase):
    def exercise(self, case):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / ".runner-group"
            with subprocess.Popen(
                ["sleep", "10"], start_new_session=True, user=1000 if case == "detached" else 1001
            ) as child:
                try:
                    if case == "normal":
                        child.terminate()
                        child.wait(timeout=2)
                    marker.write_text(str(child.pid if case in ("same", "normal") else 2000000))
                    check = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            "-c",
                            "from installer import claim_group;from pathlib import Path;claim_group(Path.cwd())",
                        ],
                        cwd=directory,
                        env=dict(os.environ, AIDEV_ENGINE_UID="1000"),
                        capture_output=True,
                        start_new_session=True,
                        timeout=3,
                    )
                    if case in ("same", "detached"):
                        self.assertNotEqual(check.returncode, 0)
                        self.assertIn(b"RuntimeError", check.stderr)
                    else:
                        self.assertEqual(check.returncode, 0, check.stderr)
                    if case != "normal":
                        self.assertIsNone(child.poll())
                finally:
                    if child.poll() is None:
                        child.terminate()
                        child.wait(timeout=2)

    def test_group(self):
        self.exercise("same")

    def test_detached(self):
        self.exercise("detached")

    def test_unrelated(self):
        self.exercise("unrelated")

    def test_normal(self):
        self.exercise("normal")


if __name__ == "__main__":
    unittest.main()
