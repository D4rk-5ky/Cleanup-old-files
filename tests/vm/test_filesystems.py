"""Tests on real filesystems. They format disks, so they run only in the project's VM."""

import hashlib
import os
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "DeleteOldFiles-MountOrDir.py"
DISK1, DISK2 = "/dev/disk/by-id/virtio-sandbox1", "/dev/disk/by-id/virtio-sandbox2"
MOUNT = Path("/mnt/cleanup-sandbox")
POOL = "cleanupsandbox"
MIB = 1024 * 1024
FILE_SIZE = 40 * MIB


def command(*args):
    """Run a system command and fail loudly if it fails."""
    result = subprocess.run([str(arg) for arg in args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{args} failed: {result.stderr or result.stdout}")
    return result.stdout


@unittest.skipUnless(
    os.environ.get("CLEANUP_SANDBOX") == "yes" and os.path.exists(DISK1) and os.path.exists(DISK2),
    "runs only in the sandbox VM (tests/vm/vm.sh run)",
)
class RealFilesystemTests(unittest.TestCase):
    """The script against filesystems created on the VM's extra disks."""

    def create(self, kind):
        """Create a filesystem, with files outside the folder that must survive."""
        MOUNT.mkdir(exist_ok=True)
        if kind == "zfs":
            command("zpool", "create", "-f", "-m", MOUNT, POOL, DISK1)
            self.addCleanup(command, "zpool", "destroy", "-f", POOL)
        else:
            command(f"mkfs.{kind}", "-F" if kind == "ext4" else "-f", DISK1)
            command("mount", DISK1, MOUNT)
            self.addCleanup(command, "umount", "--recursive", MOUNT)
        self.folder = MOUNT / "optagelser 録画"
        self.folder.mkdir()
        self.outside = MOUNT / "never delete"
        self.outside.write_bytes(os.urandom(MIB))
        os.utime(self.outside, (1, 1))
        self.outside_hash = hashlib.sha256(self.outside.read_bytes()).hexdigest()

    def fill(self, count=15, folder=None):
        """Write files with rising age order over two subfolders."""
        for number in range(count):
            path = (folder or self.folder) / f"cam{number % 2}" / f"æ{number:02}"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(os.urandom(FILE_SIZE))
            os.utime(path, (100 + number, 100 + number))
        self.sync()

    def sync(self):
        """Make the filesystem report its final usage."""
        command("sync")
        if subprocess.run(["zpool", "list", POOL], capture_output=True).returncode == 0:
            command("zpool", "sync", POOL)

    def used(self):
        """Return used bytes the way the script measures them."""
        info = os.statvfs(MOUNT)
        return (info.f_blocks - info.f_bfree) * info.f_frsize

    def limit_for(self, deletions):
        """Return a mount limit that needs exactly this many deletions."""
        return self.used() - deletions * FILE_SIZE + FILE_SIZE // 2

    def cleanup(self, *args, folder=None, code=0):
        """Run the script and check the exit code, tracebacks and outside file."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--folder", str(folder or self.folder),
             "--max-cycles", "100", *(str(arg) for arg in args)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(hashlib.sha256(self.outside.read_bytes()).hexdigest(), self.outside_hash)
        for log in SCRIPT.parent.glob("cleanup-error-*.log"):
            log.unlink()
        return result

    def left(self, folder=None):
        """Return the numbers of the remaining files."""
        return sorted(int(p.name[1:]) for p in (folder or self.folder).rglob("æ*"))

    def check_mount_limits(self, kind):
        """Size, percentage and folder limits delete exactly what is needed."""
        self.create(kind)
        self.fill()
        self.cleanup("--mount", MOUNT, "--max-mount-size", self.limit_for(3))
        self.assertEqual(self.left(), list(range(3, 15)))

        self.sync()
        info = os.statvfs(MOUNT)
        percent = int(self.limit_for(4) / (info.f_blocks * info.f_frsize) * 100)
        self.cleanup("--mount", MOUNT, "--max-mount-usage", percent)
        self.sync()
        total = info.f_blocks * info.f_frsize
        self.assertLessEqual(self.used() / total * 100, percent)
        self.assertGreater((self.used() + FILE_SIZE) / total * 100, percent)

        before = self.left()
        self.cleanup("--max-folder-size", (len(before) - 2) * FILE_SIZE)
        self.assertEqual(self.left(), before[2:])

    def test_ext4(self):
        self.check_mount_limits("ext4")

    def test_xfs(self):
        self.check_mount_limits("xfs")

    def test_btrfs(self):
        self.check_mount_limits("btrfs")

    def test_zfs(self):
        self.check_mount_limits("zfs")

    def test_btrfs_snapshot_stops_deletion(self):
        self.create("btrfs")
        command("btrfs", "subvolume", "create", self.folder / "live")
        self.fill(folder=self.folder / "live")
        command("btrfs", "subvolume", "snapshot", "-r", self.folder / "live", MOUNT / "snapshot")
        result = self.cleanup("--mount", MOUNT, "--max-mount-size", self.limit_for(3), code=1)
        self.assertIn("did not release the space", result.stdout)
        self.assertEqual(self.left(), list(range(3, 15)))
        self.assertEqual(self.left(MOUNT / "snapshot"), list(range(15)))

    def test_zfs_snapshot_with_size_limit(self):
        """The dataset's own used size shrinks although the snapshot keeps the data."""
        self.create("zfs")
        self.fill()
        command("zfs", "snapshot", f"{POOL}@before")
        self.cleanup("--mount", MOUNT, "--max-mount-size", self.limit_for(3))
        self.assertEqual(self.left(), list(range(3, 15)))
        self.assertEqual(self.left(MOUNT / ".zfs/snapshot/before"), list(range(15)))

    def test_zfs_snapshot_with_percentage_limit_stops_deletion(self):
        """Deleting gains no free space, so it must stop instead of going on."""
        self.create("zfs")
        self.fill(40)
        command("zfs", "snapshot", f"{POOL}@before")
        info = os.statvfs(MOUNT)
        percent = int(self.limit_for(6) / (info.f_blocks * info.f_frsize) * 100)
        result = self.cleanup("--mount", MOUNT, "--max-mount-usage", percent, code=1)
        self.assertIn("did not release the space", result.stdout)
        self.assertGreaterEqual(len(self.left()), 40 - 8)

    def test_btrfs_subvolume_mounted_separately_is_accepted(self):
        self.create("btrfs")
        command("btrfs", "subvolume", "create", MOUNT / "cctv")
        other = MOUNT / "mounted here"
        other.mkdir()
        command("mount", "-o", "subvol=cctv", DISK1, other)
        self.fill(6, folder=other)
        self.cleanup("--mount", MOUNT, "--max-mount-size", self.limit_for(2), folder=other)
        self.assertEqual(self.left(other), list(range(2, 6)))

    def test_zfs_child_dataset_needs_its_own_mount(self):
        self.create("zfs")
        command("zfs", "create", f"{POOL}/cctv")
        self.fill(4, folder=MOUNT / "cctv")
        result = self.cleanup("--mount", MOUNT, "--max-mount-size", 1, folder=MOUNT / "cctv", code=2)
        self.assertIn("not on the same filesystem", result.stderr)
        self.assertEqual(self.left(MOUNT / "cctv"), list(range(4)))
        self.cleanup("--mount", MOUNT / "cctv", "--max-mount-size", int(2.5 * FILE_SIZE), folder=MOUNT / "cctv")
        self.assertEqual(self.left(MOUNT / "cctv"), [2, 3])

    def test_other_disk_inside_the_folder(self):
        """A mount limit leaves another disk alone; a folder limit includes it."""
        self.create("ext4")
        self.fill(4)
        other = self.folder / "other disk"
        other.mkdir()
        command("mkfs.xfs", "-f", DISK2)
        command("mount", DISK2, other)
        (other / "æ99").write_bytes(b"x" * MIB)
        os.utime(other / "æ99", (1, 1))
        self.cleanup("--mount", MOUNT, "--max-mount-size", self.limit_for(2))
        self.assertEqual(self.left(), [2, 3, 99])
        self.cleanup("--mount", MOUNT, "--max-mount-size", 1, folder=other, code=2)
        self.cleanup("--max-folder-size", 2 * FILE_SIZE)
        self.assertEqual(self.left(), [2, 3])


if __name__ == "__main__":
    unittest.main()
