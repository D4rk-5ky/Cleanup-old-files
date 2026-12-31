"""Runs the cleanup script against simulated filesystems, confined to one folder.

    python3 simulator.py SCRIPT WORK_FOLDER SIMULATION_JSON [script arguments...]

The real, unchanged script is loaded. Only its view of the system is replaced:
disk usage, device numbers, the mount table and the clock. Files are real, but
small and inside WORK_FOLDER. A guard ends the process with exit code 97 if it
tries to change anything outside WORK_FOLDER, start a program or use a network.

What is simulated, and where the behaviour comes from:

* btrfs frees deleted space at the next commit, every 30 seconds by default.
  https://btrfs.readthedocs.io/en/latest/ch-mount-options.html (commit=)
* ZFS frees it with the next transaction group, at most 5 seconds by default.
  https://openzfs.github.io/openzfs-docs/man/master/4/zfs.4.html (zfs_txg_timeout)
* ZFS reports total = referenced + available, and free = available. Data held only
  by a snapshot is not "referenced", but does not become available either.
  OpenZFS 2.4.1, module/os/linux/zfs/zfs_vfsops.c, zfs_statvfs()
* The mount table and file descriptor information use the format of
  proc_pid_mountinfo(5) and proc_pid_fdinfo(5).
* btrfs subvolumes have their own device number, but the mount table shows the one
  of the filesystem. XFS frees space slightly late. Both were measured in the
  project's virtual machine tests (tests/vm).
"""

import collections
import errno
import importlib.util
import json
import os
import pathlib
import shutil
import stat
import sys
import time

BLOCKED = 97
RELEASE_DELAY = {"ext4": 0, "xfs": 1, "btrfs": 30, "zfs": 5}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

# Position of the changed path and of its folder descriptor in each audit event.
PATH_EVENTS = {
    "os.remove": [(0, 1)], "os.rmdir": [(0, 1)], "os.mkdir": [(0, 2)],
    "os.rename": [(0, 2), (1, 3)], "os.link": [(1, 3)], "os.symlink": [(1, 2)],
    "os.chmod": [(0, 2)], "os.chown": [(0, 3)], "os.utime": [(0, 3)],
    "os.truncate": [(0, None)], "os.setxattr": [(0, None)], "os.removexattr": [(0, None)],
}
FORBIDDEN_EVENTS = (
    "subprocess.", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork",
    "os.kill", "pty.", "socket.", "ctypes.",
)


def install_guard(work):
    """Stop the process at the first attempt to act outside the work folder."""

    def block(event, detail):
        """Report the attempt and end at once, so nothing can catch it."""
        os.write(2, f"SIMULATOR BLOCKED {event}: {detail!r}\n".encode("ascii", "backslashreplace"))
        os._exit(BLOCKED)

    def is_inside(path, folder_fd=None, follow=False):
        """Resolve links and tell whether a path is inside the work folder."""
        if isinstance(path, int):
            path, follow = f"/proc/self/fd/{path}", True
        path = os.fsdecode(path)
        if folder_fd not in (None, -1):
            path = os.path.join(os.readlink(f"/proc/self/fd/{folder_fd}"), path)
        if not follow:
            path = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        else:
            path = os.path.realpath(path)
        return path.startswith(work + os.sep)

    def guard(event, args):
        """Python calls this before every sensitive operation."""
        if event == "open":
            path, _, flags = args
            if flags & WRITE_FLAGS and not isinstance(path, int) and not is_inside(path, follow=True):
                block(event, path)
        elif event in PATH_EVENTS:
            for path_at, fd_at in PATH_EVENTS[event]:
                if not is_inside(args[path_at], None if fd_at is None else args[fd_at]):
                    block(event, args[path_at])
        elif event.startswith(FORBIDDEN_EVENTS):
            block(event, args)

    sys.addaudithook(guard)


class Clock:
    """A clock that skips waiting time, so a 60 second wait takes no time."""

    def __init__(self):
        self.real = time.monotonic
        self.skipped = 0.0

    def monotonic(self):
        """Return real time plus everything that was slept."""
        return self.real() + self.skipped

    def sleep(self, seconds):
        """Skip forward instead of waiting."""
        self.skipped += seconds


class Info:
    """A real stat result with some values replaced."""

    def __init__(self, real, **replaced):
        self._real = real
        self.__dict__.update(replaced)

    def __getattr__(self, name):
        return getattr(self._real, name)


class Filesystem:
    """One simulated filesystem on a folder inside the work folder.

    Options: kind, root, size, other (bytes used by other data), held (a snapshot
    or open program keeps deleted data), growth (bytes written per second by
    someone else), read_only (folders), subvolumes (folder: separately mounted?).
    """

    def __init__(self, number, work, clock, root, kind="ext4", size=10**9, other=0, held=False,
                 growth=0, read_only=(), subvolumes=None):
        self.kind, self.size, self.other, self.held = kind, size, other, held
        self.growth, self.clock, self.started = growth, clock, clock.monotonic()
        self.root = os.path.realpath(os.path.join(work, root))
        self.read_only = [os.path.join(self.root, folder) for folder in read_only]
        self.device = os.makedev(0, 200 + number)
        self.deleted = []
        # Folder: device number seen by stat. Mounted folders also have a mount ID.
        self.devices = {self.root: self.device}
        self.mounts = {self.root: number * 100}
        for index, (folder, mounted) in enumerate((subvolumes or {}).items(), start=1):
            path = os.path.join(self.root, folder)
            self.devices[path] = os.makedev(0, 200 + number * 100 + index)
            if mounted:
                self.mounts[path] = number * 100 + index

    def usage(self, live):
        """Return total, used and free bytes as statvfs reports them."""
        now = self.clock.monotonic()
        waiting = sum(size for moment, size in self.deleted if now < moment + RELEASE_DELAY[self.kind])
        released = sum(size for _, size in self.deleted) - waiting
        snapshot = released if self.held else 0
        used = live + self.other + waiting + int(self.growth * (now - self.started))
        free = self.size - used - snapshot
        if self.kind == "zfs":
            return used + free, used, free
        return self.size, used + snapshot, free


class System:
    """The simulated computer: replaces what the script asks the real one."""

    def __init__(self, work, filesystems):
        self.clock = Clock()
        self.filesystems = [Filesystem(1, work, self.clock, ".")]
        for number, options in enumerate(filesystems, start=2):
            self.filesystems.append(Filesystem(number, work, self.clock, **options))
        self.real_fstat, self.real_unlink = os.fstat, os.unlink
        self.real_lstat = pathlib.Path.lstat
        self.real_read_text = pathlib.Path.read_text
        self.real_read_bytes = pathlib.Path.read_bytes

    @staticmethod
    def deepest(path, folders):
        """Return the innermost of folders that contains path, or None."""
        found = [folder for folder in folders if path == folder or path.startswith(folder + os.sep)]
        return max(found, key=len, default=None)

    def filesystem_of(self, path):
        """Return the simulated filesystem that holds a path."""
        path = os.path.realpath(path)
        root = self.deepest(path, [filesystem.root for filesystem in self.filesystems])
        return next((f for f in self.filesystems if f.root == root), None)

    def disk_usage(self, path):
        """Replace shutil.disk_usage()."""
        filesystem = self.filesystem_of(path)
        if filesystem is None:
            raise OSError(errno.ENOENT, "Not a simulated filesystem")
        live = 0
        for folder, _, names in os.walk(filesystem.root):
            if self.filesystem_of(folder) is filesystem:
                live += sum(self.real_lstat(pathlib.Path(folder, name)).st_size for name in names)
        return collections.namedtuple("usage", "total used free")(*filesystem.usage(live))

    def fstat(self, fd):
        """Replace os.fstat(): folders get the simulated device number."""
        info = self.real_fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            path = os.path.realpath(f"/proc/self/fd/{fd}")
            filesystem = self.filesystem_of(path)
            if filesystem is not None:
                return Info(info, st_dev=filesystem.devices[self.deepest(path, filesystem.devices)])
        return info

    def lstat(self, path):
        """Replace Path.lstat(): block counts do not depend on the real disk."""
        info = self.real_lstat(path)
        return Info(info, st_blocks=-(-info.st_size // 512))

    def unlink(self, path, *, dir_fd=None):
        """Replace os.unlink(): remember the space and refuse read-only snapshots."""
        folder = "." if dir_fd is None else os.readlink(f"/proc/self/fd/{dir_fd}")
        full = os.path.join(folder, os.fspath(path))
        filesystem = self.filesystem_of(os.path.dirname(full) or ".")
        if filesystem is not None:
            if self.deepest(os.path.realpath(full), filesystem.read_only):
                raise OSError(errno.EROFS, "Read-only file system")
            size = os.lstat(full).st_size
            self.real_unlink(path, dir_fd=dir_fd)
            filesystem.deleted.append((self.clock.monotonic(), size))
        else:
            self.real_unlink(path, dir_fd=dir_fd)

    def read_text(self, path, *args, **kwargs):
        """Replace Path.read_text() for /proc/self/fdinfo."""
        if str(path).startswith("/proc/self/fdinfo/"):
            target = os.path.realpath(f"/proc/self/fd/{path.name}")
            filesystem = self.filesystem_of(target)
            if filesystem is not None:
                mount = filesystem.mounts[self.deepest(target, filesystem.mounts)]
                return f"pos:\t0\nflags:\t012100000\nmnt_id:\t{mount}\nino:\t1\n"
        return self.real_read_text(path, *args, **kwargs)

    def read_bytes(self, path):
        """Replace Path.read_bytes() for the mount table."""
        if str(path) != "/proc/self/mountinfo":
            return self.real_read_bytes(path)
        lines = []
        for filesystem in self.filesystems:
            device = f"{os.major(filesystem.device)}:{os.minor(filesystem.device)}"
            for folder, mount in filesystem.mounts.items():
                point = os.fsencode(folder).replace(b"\\", b"\\134").replace(b" ", b"\\040")
                lines.append(b"%d 1 %s / %s rw,relatime shared:1 - %s simulated rw\n" % (
                    mount, device.encode(), point, filesystem.kind.encode()))
        return b"".join(lines)

    def install(self):
        """Put all replacements in place, in this process only."""
        time.monotonic, time.sleep = self.clock.monotonic, self.clock.sleep
        shutil.disk_usage, os.fstat, os.unlink = self.disk_usage, self.fstat, self.unlink
        pathlib.Path.lstat = lambda path: self.lstat(path)
        pathlib.Path.read_text = lambda path, *args, **kwargs: self.read_text(path, *args, **kwargs)
        pathlib.Path.read_bytes = lambda path: self.read_bytes(path)


def swap_before_delete(script, work):
    """Imitate an attack: swap data/cam1 for a link to "outside" before deleting."""
    original = script.unlink_inside

    def swapped(*args):
        """Swap the folder, then let the script continue."""
        cam = os.path.join(work, "data folder", "cam1")
        os.rename(cam, os.path.join(work, "moved"))
        os.symlink(os.path.join(work, "outside"), cam)
        return original(*args)

    script.unlink_inside = swapped


def main():
    """Load the script, confine it, simulate the system and run it."""
    script_path, work, options = sys.argv[1], os.path.realpath(sys.argv[2]), json.loads(sys.argv[3])
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("cleanup", script_path)
    script = importlib.util.module_from_spec(spec)
    install_guard(work)
    spec.loader.exec_module(script)

    # Keep lock files and error logs inside the work folder.
    script.LOCK_DIR = pathlib.Path(work, "locks")
    script.__file__ = os.path.join(work, os.path.basename(script_path))
    sys.argv = [script_path, *sys.argv[4:]]

    System(work, options.get("filesystems", [])).install()
    if options.get("swap_folder"):
        swap_before_delete(script, work)
    script.main()


if __name__ == "__main__":
    main()
