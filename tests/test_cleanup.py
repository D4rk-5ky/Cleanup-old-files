"""Simulated tests for DeleteOldFiles-MountOrDir.py.

    python3 -m unittest discover -s tests

Needs only Python: no virtual machine, root, extra packages or network. Every test
runs the real script through simulator.py, which imitates ext4, XFS, btrfs and ZFS
and blocks any change outside the test's own folder in tests/.work.
"""

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
PROJECT = TESTS.parent
SCRIPT = PROJECT / "DeleteOldFiles-MountOrDir.py"
WORK = TESTS / ".work"
FILE = 40960


def tearDownModule():
    """Remove the work folder if no other test run is using it."""
    try:
        WORK.rmdir()
    except OSError:
        pass


class CleanupTestCase(unittest.TestCase):
    """Shared set-up: a private work folder with a data folder with spaces."""

    def setUp(self):
        WORK.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="cleanup test ", dir=WORK)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.temp_logs = self.base / "tmp"
        self.temp_logs.mkdir()
        self.locks = self.base / "locks"
        self.locks.mkdir()
        self.data = self.base / "data folder"
        (self.data / "cam1").mkdir(parents=True)
        (self.data / "cam2").mkdir()

    def make_file(self, name, mtime, size=1000):
        """Create a data file with a fixed modification time."""
        path = self.data / name
        path.write_bytes(b"x" * size)
        os.utime(path, (mtime, mtime))
        return path

    def environment(self, **extra):
        """Return a minimal, cron-like environment."""
        return {"PATH": "/usr/bin:/bin", "TMPDIR": str(self.temp_logs), **extra}

    def command(self, *args, simulation=None):
        """Return the command that runs the script in the simulator."""
        return [
            sys.executable, "-B", str(TESTS / "simulator.py"), str(SCRIPT), str(self.base),
            json.dumps(simulation or {}),
            *(arg if isinstance(arg, bytes) else str(arg) for arg in args),
        ]

    def run_script(self, *args, simulation=None, **env):
        """Run the script without a terminal and return the result."""
        result = subprocess.run(
            self.command(*args, simulation=simulation),
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
            errors="replace", env=self.environment(**env), timeout=60,
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("SIMULATOR BLOCKED", result.stderr)
        return result

    def start_blocked_run(self, folder, *args):
        """Start a run that takes its lock and then waits because nobody reads its output."""
        for number in range(300):
            (folder / f"{number:04}").write_bytes(b"x")
        before = set(self.locks.iterdir())
        process = subprocess.Popen(
            self.command("--folder", folder, "--max-folder-size", 1, "--max-cycles", 280, *args),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=self.environment(PYTHONUNBUFFERED="1"), pipesize=4096,
        )
        self.addCleanup(lambda: (process.kill(), process.communicate()))
        previous = None
        for _ in range(400):
            count = len(os.listdir(folder))
            if set(self.locks.iterdir()) - before and 20 < count < 300 and count == previous:
                return process
            previous = count
            time.sleep(0.1)
        self.fail("The run did not start")

    def remaining(self):
        """Return the names of the data files that still exist."""
        return sorted(p.name for p in self.data.rglob("*") if p.is_file())

    def error_logs(self):
        """Return the error logs of the script."""
        return list(self.base.glob("cleanup-error-*.log"))

    def assert_clean_exit(self):
        """Check that no lock, temporary log or error log is left behind."""
        self.assertEqual(list(self.locks.iterdir()), [])
        self.assertEqual(list(self.temp_logs.iterdir()), [])
        self.assertEqual(self.error_logs(), [])


class DeletionTests(CleanupTestCase):
    """Which files are deleted, and when the script stops."""

    def test_oldest_first_across_subfolders(self):
        self.make_file("cam1/newest", 300)
        self.make_file("cam2/oldest", 100)
        self.make_file("cam1/middle", 200)
        result = self.run_script("--folder", self.data, "--max-folder-size", 1500, "--max-cycles", 10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.remaining(), ["newest"])
        self.assertLess(result.stdout.index("oldest\n"), result.stdout.index("middle\n"))
        self.assert_clean_exit()

    def test_nothing_deleted_at_the_limit(self):
        self.make_file("cam1/a", 100)
        result = self.run_script("--folder", self.data, "--max-folder-size", 1000, "--max-cycles", 10)
        self.assertEqual(result.returncode, 0)
        self.assertIn("Cleanup limits are OK", result.stdout)
        self.assertEqual(self.remaining(), ["a"])
        self.assert_clean_exit()

    def test_max_cycles_stops_deletion(self):
        for number in range(5):
            self.make_file(f"cam1/{number}", 100 + number)
        result = self.run_script("--folder", self.data, "--max-folder-size", 1, "--max-cycles", 2)
        self.assertEqual(result.returncode, 0)
        self.assertIn("Reached max cycles (2)", result.stdout)
        self.assertEqual(self.remaining(), ["2", "3", "4"])
        self.assert_clean_exit()

    def test_mount_limits_delete_only_from_folder(self):
        outside = self.base / "outside"
        outside.write_bytes(b"keep")
        os.utime(outside, (1, 1))
        for limit in (("--max-mount-usage", 0), ("--max-mount-size", 1)):
            with self.subTest(limit=limit[0]):
                self.make_file("cam1/a", 100)
                self.make_file("cam1/b", 200)
                result = self.run_script("--mount", self.base, *limit, "--folder", self.data, "--max-cycles", 1)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(self.remaining(), ["b"])
                self.assertTrue(outside.exists())

    def test_mount_without_folder_is_refused(self):
        self.make_file("cam1/a", 100)
        result = self.run_script("--mount", self.data, "--max-mount-size", 1, "--max-cycles", 1)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.remaining(), ["a"])

    def test_links_are_not_counted_followed_or_deleted(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "big").write_bytes(b"x" * 100000)
        os.utime(outside / "big", (1, 1))
        (self.data / "file link").symlink_to(outside / "big")
        (self.data / "folder link").symlink_to(outside)
        self.make_file("cam1/a", 500)
        result = self.run_script("--folder", self.data, "--max-folder-size", 1000, "--max-cycles", 5)
        self.assertEqual(result.returncode, 0)
        self.assertTrue((self.data / "cam1/a").exists())
        self.assertTrue((self.data / "file link").is_symlink())
        self.assertTrue((outside / "big").exists())

    def test_folder_swapped_for_link_cannot_redirect_deletion(self):
        """Safety test: a subfolder becomes a link between scan and deletion."""
        outside = self.base / "outside"
        outside.mkdir()
        file = self.make_file("cam1/a", 100)
        os.link(file, outside / "a")
        result = self.run_script(
            "--folder", self.data, "--max-folder-size", 1, "--max-cycles", 1,
            simulation={"swap_folder": True})
        self.assertEqual(result.returncode, 1)
        self.assertTrue((outside / "a").exists())


class SimulatedFilesystemTests(CleanupTestCase):
    """The script on simulated ext4, XFS, btrfs and ZFS.

    The same situations are tested on real filesystems in tests/vm.
    """

    def fill(self, count=10, folder=""):
        """Create files 00, 01, ... from old to new, spread over two folders."""
        for number in range(count):
            self.make_file(f"{folder or f'cam{number % 2 + 1}'}/{number:02}", 100 + number, size=FILE)

    def clean_mount(self, limit, *args, mount=None, folder=None, others=(), **filesystem):
        """Run with --mount on one simulated filesystem below the data folder."""
        return self.run_script(
            "--mount", mount or self.data, "--folder", folder or self.data, "--max-cycles", 100,
            *(limit if isinstance(limit, tuple) else ("--max-mount-size", limit)), *args,
            simulation={"filesystems": [{"root": "data folder", **filesystem}, *others]})

    def assert_deleted(self, count, total=10):
        """Check that exactly the oldest files are gone."""
        self.assertEqual(self.remaining(), [f"{number:02}" for number in range(count, total)])

    def test_size_limit_deletes_exactly_enough(self):
        """Regression: 1.0.7 emptied the folder on btrfs and ZFS."""
        for kind in ("ext4", "xfs", "btrfs", "zfs"):
            with self.subTest(kind=kind):
                self.fill()
                result = self.clean_mount(7 * FILE, kind=kind)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assert_deleted(3)
                self.assert_clean_exit()

    def test_percentage_limit_deletes_exactly_enough(self):
        for kind in ("ext4", "xfs", "btrfs", "zfs"):
            with self.subTest(kind=kind):
                self.fill()
                result = self.clean_mount(("--max-mount-usage", 80), kind=kind, size=20 * FILE, other=10 * FILE)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assert_deleted(4)

    def test_snapshot_or_open_file_stops_deletion(self):
        for kind in ("ext4", "btrfs"):
            with self.subTest(kind=kind):
                self.fill()
                result = self.clean_mount(7 * FILE, kind=kind, held=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("did not release the space", result.stdout)
                self.assert_deleted(3)

    def test_zfs_snapshot_with_percentage_limit_stops_deletion(self):
        """ZFS lowers "used" although the snapshot keeps the data."""
        self.fill()
        result = self.clean_mount(("--max-mount-usage", 80), kind="zfs", held=True, size=20 * FILE, other=10 * FILE)
        self.assertEqual(result.returncode, 1)
        self.assertIn("did not release the space", result.stdout)
        self.assert_deleted(4)

    def test_zfs_snapshot_with_size_limit_counts_the_dataset(self):
        self.fill()
        result = self.clean_mount(7 * FILE, kind="zfs", held=True)
        self.assertEqual(result.returncode, 0)
        self.assert_deleted(3)

    def test_other_programs_writing_meanwhile_is_not_an_error(self):
        """The space comes back, but new recordings use part of it: 3 deletions, then 2."""
        self.fill()
        result = self.clean_mount(7.5 * FILE, kind="btrfs", growth=FILE / 40)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assert_deleted(5)

    def test_folder_on_another_filesystem_is_refused(self):
        self.fill(folder="cam1")
        for kind in ("ext4", "zfs"):
            with self.subTest(kind=kind):
                result = self.clean_mount(
                    1, kind=kind, folder=self.data / "cam1", others=[{"root": "data folder/cam1", "kind": kind}])
                self.assertEqual(result.returncode, 2)
                self.assertIn("not on the same filesystem", result.stderr)
                self.assert_deleted(0)

    def test_btrfs_subvolumes_belong_to_the_same_filesystem(self):
        for mounted in (False, True):
            with self.subTest(mounted=mounted):
                self.fill(folder="cam1")
                result = self.clean_mount(
                    7 * FILE, kind="btrfs", folder=self.data / "cam1", subvolumes={"cam1": mounted})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_deleted(3)

    def test_other_disk_inside_the_folder(self):
        """A mount limit leaves another disk alone; a folder limit includes it."""
        self.fill(4, folder="cam1")
        self.make_file("cam2/99", 1, size=FILE)
        others = [{"root": "data folder/cam2", "kind": "xfs"}]
        self.assertEqual(self.clean_mount(2 * FILE, others=others).returncode, 0)
        self.assertEqual(self.remaining(), ["02", "03", "99"])
        self.run_script("--folder", self.data, "--max-folder-size", 2 * FILE, "--max-cycles", 9,
                        simulation={"filesystems": others})
        self.assertEqual(self.remaining(), ["02", "03"])

    def test_read_only_snapshot_inside_the_folder_is_reported(self):
        self.fill(4, folder="cam1")
        result = self.clean_mount(1, kind="btrfs", subvolumes={"cam1": False}, read_only=["cam1"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("Read-only file system", result.stdout)
        self.assert_deleted(0, 4)


class NameTests(CleanupTestCase):
    """File and folder names in any language, or in none."""

    NAMES = [
        "æøå ÆØÅ.mp4", "Ünïcödé ß.mp4", "カメラ録画.mp4", "摄像头.mp4", "كاميرا.mp4", "камера.mp4",
        "กล้อง.mp4", "📷 🎥.mp4", "e\u0301 decomposed.mp4", "new\nline.mp4", "\x1b[31mred.mp4",
        "-rf", " leading space", "latin1 \udce6\udcf8\udce5.mp4", "bytes \udcff\udcfe.mp4",
    ]
    LOCALES = [
        {"LC_ALL": "C"}, {"LC_ALL": "C.UTF-8"}, {"LC_ALL": "da_DK.UTF-8"},
        {"LC_ALL": "da_DK.ISO-8859-1"}, {"LC_ALL": "ja_JP.EUC-JP"},
        {"PYTHONIOENCODING": "ascii:strict"}, {"PYTHONIOENCODING": "utf-8:strict"},
        {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"},
    ]

    def test_every_name_is_deleted_in_every_locale(self):
        """Regression: 1.0.7 crashed before deleting a name it could not print."""
        folder = self.data / "optagelser 録画 \udce6"
        folder.mkdir()
        for environment in self.LOCALES:
            with self.subTest(environment=environment):
                for number, name in enumerate(self.NAMES):
                    (folder / name).write_bytes(b"x")
                    os.utime(folder / name, (100 + number, 100 + number))
                newest = self.make_file("cam1/newest", 9999, size=1)
                result = self.run_script(
                    "--folder", os.fsencode(self.data), "--max-folder-size", 1, "--max-cycles", 100,
                    **environment)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(os.listdir(folder), [])
                self.assertTrue(newest.exists())
                self.assertNotIn("\x1b", result.stdout)
                self.assertIn(r"new\x0aline.mp4", result.stdout)
                self.assert_clean_exit()

    def test_folder_option_with_undecodable_name(self):
        folder = self.data / "mappe \udce6"
        folder.mkdir()
        (folder / "a").write_bytes(b"xx")
        result = self.run_script(
            "--folder", os.fsencode(folder), "--max-folder-size", 1, "--max-cycles", 5,
            PYTHONIOENCODING="utf-8:strict")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(os.listdir(folder), [])

    def test_utf8_names_are_shown_unchanged(self):
        self.make_file("cam1/æøå 録画.mp4", 100)
        result = self.run_script(
            "--folder", self.data, "--max-folder-size", 1, "--max-cycles", 5, LC_ALL="C.UTF-8")
        self.assertIn("æøå 録画.mp4", result.stdout)


class LockLogAndSignalTests(CleanupTestCase):
    """Lock keys, error log and signal behaviour."""

    LIMIT = ("--max-folder-size", 1, "--max-cycles", 5)

    def test_same_key_fails_and_other_key_runs(self):
        first = self.start_blocked_run(self.data / "cam1", "--lock-key", "kamera æ")
        self.make_file("cam2/a", 100)

        blocked = self.run_script("--folder", self.data / "cam2", *self.LIMIT, "--lock-key", "kamera æ")
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("Another instance is already running", blocked.stderr)
        self.assertTrue((self.data / "cam2/a").exists())

        other = self.run_script("--folder", self.data / "cam2", *self.LIMIT, "--lock-key", "other")
        self.assertEqual(other.returncode, 0)
        self.assertFalse((self.data / "cam2/a").exists())

        self.assertEqual(len(list(self.locks.iterdir())), 1)
        first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0)
        self.assert_clean_exit()

    def test_default_key_follows_the_folder(self):
        self.start_blocked_run(self.data / "cam1")
        self.make_file("cam2/a", 100)
        (self.base / "alias").symlink_to(self.data / "cam1")
        same = self.run_script("--folder", self.base / "alias", *self.LIMIT)
        self.assertEqual(same.returncode, 1)
        self.assertIn("Another instance is already running", same.stderr)
        self.assertEqual(self.run_script("--folder", self.data / "cam2", *self.LIMIT).returncode, 0)

    def test_signals_remove_the_lock_and_save_a_log(self):
        for number, signum in enumerate((signal.SIGINT, signal.SIGTERM, signal.SIGHUP), start=1):
            with self.subTest(signal=signum.name):
                process = self.start_blocked_run(self.data / "cam1")
                process.send_signal(signum)
                _, stderr = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 1)
                self.assertNotIn("Traceback", stderr)
                self.assertEqual(list(self.locks.iterdir()), [])
                self.assertIn(f"Received signal {int(signum)}", stderr)
                self.assertGreater(len(os.listdir(self.data / "cam1")), 20, "the run was not interrupted")
                self.assertEqual(len(self.error_logs()), 1)
                self.error_logs()[0].unlink()

    def test_run_after_kill_9_works_and_removes_the_leftover(self):
        """Regression: in 1.0.7 a killed run blocked all later runs silently."""
        process = self.start_blocked_run(self.data / "cam1")
        process.kill()
        process.communicate()
        self.assertEqual(len(list(self.locks.iterdir())), 1)
        result = self.run_script("--folder", self.data / "cam1", "--max-folder-size", 1, "--max-cycles", 300)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(self.remaining()), 1)
        self.assertEqual(list(self.locks.iterdir()), [])

    def test_link_in_place_of_the_lock_is_refused(self):
        victim = self.base / "victim"
        victim.write_text("keep")
        (self.locks / "cleanup-old-files-x.lock").symlink_to(victim)
        self.make_file("cam1/a", 100)
        result = self.run_script("--folder", self.data, *self.LIMIT, "--lock-key", "x")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Failed to create lock file", result.stdout)
        self.assertEqual((self.remaining(), victim.read_text()), (["a"], "keep"))

    def test_two_keys_on_one_folder_do_not_fail_on_vanished_files(self):
        for number in range(400):
            self.make_file(f"cam1/{number}", 100 + number, size=1)
        command = self.command("--folder", self.data, "--max-folder-size", 20, "--max-cycles", 400, "--lock-key")
        runs = [subprocess.Popen([*command, key], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                 text=True, env=self.environment()) for key in ("one", "two")]
        for run in runs:
            _, stderr = run.communicate(timeout=60)
            self.assertEqual((run.returncode, stderr), (0, ""))
        self.assertIn(len(self.remaining()), (19, 20))

    def test_error_saves_log_with_settings_and_exit_code(self):
        result = self.run_script(
            "--mount", self.data, "--max-mount-size", 1, "--folder", self.data, "--max-cycles", 1)
        self.assertEqual(result.returncode, 1)
        logs = self.error_logs()
        self.assertEqual(len(logs), 1)
        text = logs[0].read_text(encoding="utf-8")
        for expected in ("DELETE OLD FILES", "Cleanup folder", "Mount check", "Max mount size",
                         "Lock key", "no more files to delete", "Exit code: 1"):
            self.assertIn(expected, text)
        self.assertEqual(list(self.locks.iterdir()), [])
        self.assertEqual(list(self.temp_logs.iterdir()), [])


class CommandLineTests(CleanupTestCase):
    """Options, validation and consistency with the documentation."""

    def test_script_starts_without_the_simulator(self):
        """--version creates no files, so the plain script can be started."""
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--version"], capture_output=True, text=True,
                                env=self.environment(), timeout=60)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_invalid_arguments_are_rejected(self):
        folder, mount = ("--folder", self.data), ("--mount", self.data)
        size, cycles = ("--max-folder-size", "1G"), ("--max-cycles", 1)
        cases = [
            (*folder, *size),
            (*folder, *size, "--max-cycles", 0),
            cycles,
            (*folder, *cycles),
            (*mount, *cycles),
            (*mount, *folder, *cycles),
            (*folder, "--max-mount-usage", 50, *cycles),
            (*folder, "--max-mount-size", "1G", *cycles),
            (*mount, *folder, "--max-mount-usage", 101, *cycles),
            (*folder, "--max-folder-size", "G", *cycles),
            (*folder, "--max-folder-size", "abc", *cycles),
            (*folder, "--max-folder-size", 0, *cycles),
            (*folder, "--max-folder-size", "inf", *cycles),
            (*folder, "--max-folder-size", "nan", *cycles),
            ("--folder", self.base / "missing", *size, *cycles),
            ("--folder", "", *size, *cycles),
            ("--folder", "/", *size, *cycles),
            (*folder, *size, *cycles, "--lock-key", ""),
            (*folder, *size, *cycles, "--lock-key", "../x"),
            (*folder, *size, *cycles, "--lock-key", "a\nb"),
        ]
        self.make_file("cam1/a", 100)
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(self.run_script(*case).returncode, 2)
        self.assertEqual(self.remaining(), ["a"])
        self.assert_clean_exit()

    def test_size_units(self):
        sizes = {"1": "1.00 B", "1.5K": "1.50 KiB", "2MB": "2.00 MiB", "500GiB": "500.00 GiB",
                 "2t": "2.00 TiB", "3PB": "3.00 PiB", "5000P": "5000.00 PiB"}
        for text, shown in sizes.items():
            with self.subTest(size=text):
                result = self.run_script("--folder", self.data, "--max-folder-size", text, "--max-cycles", 1)
                self.assertIn(f"Max folder size    : {shown}\n", result.stdout)

    def test_version_matches_history(self):
        result = self.run_script("--version")
        self.assertEqual(result.returncode, 0)
        version = result.stdout.split()[-1]
        self.assertRegex(version, r"^\d+\.\d{1,2}\.\d{1,2}$")
        history = (PROJECT / "VERSIONING.md").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"^## (\S+)", history, re.MULTILINE).group(1), version)

    def test_every_option_is_documented(self):
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        readme = (PROJECT / "README.md").read_text(encoding="utf-8")
        options = set(re.findall(r"--[a-z][a-z-]+", result.stdout))
        self.assertIn("--max-cycles", options)
        for option in options:
            self.assertIn(f"`{option}`", readme)


if __name__ == "__main__":
    unittest.main()
