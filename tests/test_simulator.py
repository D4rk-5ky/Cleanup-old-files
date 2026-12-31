"""Tests that the simulator really keeps a script inside its work folder."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
WORK = TESTS / ".work"
BLOCKED = 97


def tearDownModule():
    """Remove the work folder if no other test run is using it."""
    try:
        WORK.rmdir()
    except OSError:
        pass


class GuardTests(unittest.TestCase):
    """Each forbidden action must end the process before it happens."""

    def setUp(self):
        WORK.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="guard test ", dir=WORK)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.inside = self.base / "inside"
        self.inside.mkdir()
        # Still in tests/.work, but outside the folder the script may change.
        self.victim = self.base / "victim"
        self.victim.write_text("keep")

    def run_code(self, code):
        """Run a small script in the simulator."""
        script = self.base / "script.py"
        script.write_text(f"import os, shutil, socket, subprocess\nVICTIM = {str(self.victim)!r}\n"
                          f"def main():\n    {code}\n    print('finished')\n")
        return subprocess.run(
            [sys.executable, "-B", str(TESTS / "simulator.py"), str(script), str(self.inside), json.dumps({})],
            capture_output=True, text=True, cwd=self.inside, timeout=60,
            env={"PATH": "/usr/bin:/bin", "TMPDIR": str(self.inside)})

    def test_actions_outside_the_work_folder_are_blocked(self):
        actions = [
            "open(VICTIM, 'w')", "open(VICTIM, 'a')", "open('../new', 'x')",
            "os.open(VICTIM, os.O_RDWR)", "os.unlink(VICTIM)", "os.remove('../victim')",
            "os.unlink('victim', dir_fd=os.open('..', os.O_RDONLY))",
            "os.rename(VICTIM, 'stolen')", "shutil.move(VICTIM, 'stolen')", "os.truncate(VICTIM, 0)",
            "os.chmod(VICTIM, 0)", "os.utime(VICTIM, (1, 1))", "os.mkdir('../new')", "os.rmdir('../inside')",
            "shutil.rmtree('..')", "os.symlink('x', '../new')",
            "(os.symlink(VICTIM, 'link'), open('link', 'w'))",
            "subprocess.run(['true'])", "os.system('true')", "os.fork()",
            "socket.socket()", "socket.create_connection(('192.0.2.1', 80))",
        ]
        for action in actions:
            with self.subTest(action=action):
                result = self.run_code(action)
                self.assertEqual(result.returncode, BLOCKED, result.stderr)
                self.assertIn("SIMULATOR BLOCKED", result.stderr)
                self.assertNotIn("finished", result.stdout)
                self.assertEqual(self.victim.read_text(), "keep")
                self.assertEqual(sorted(os.listdir(self.base)), ["inside", "script.py", "victim"])

    def test_normal_work_inside_the_folder_is_allowed(self):
        result = self.run_code("(open('a', 'w').close(), os.rename('a', 'b'), os.unlink('b'), open(VICTIM).close())")
        self.assertEqual((result.returncode, result.stdout), (0, "finished\n"), result.stderr)


if __name__ == "__main__":
    unittest.main()
