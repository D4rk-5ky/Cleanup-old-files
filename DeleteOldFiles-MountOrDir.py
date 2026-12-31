#!/usr/bin/env python3

###############################################################################
# Purpose:
#   Delete the oldest files in one folder until that folder, and/or the
#   filesystem it is on, is within the configured limits. Files outside the
#   folder are never deleted.
#
# WARNING:
#   This script permanently deletes files. Use at your own risk.
###############################################################################

import argparse
import atexit
import fcntl
import hashlib
import math
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path


VERSION = "1.0.10"
LOCK_DIR = Path("/tmp")

# How long to wait for the filesystem to report deleted space as free.
# btrfs and ZFS do this in the background, normally within 30 seconds.
SETTLE_SECONDS = 60

LOCK_FILE = None
LOCK_FD = None
TMP_LOG = None
LOG_FILE = None
FILESYSTEM_IDS = {}


# =============================================================================
# Logging setup and helpers
# =============================================================================

def setup_logging():
    """
    Create a temporary log file and define the final error log path.
    """
    global TMP_LOG
    global LOG_FILE

    script_dir = Path(__file__).resolve().parent
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

    LOG_FILE = script_dir / f"cleanup-error-{timestamp}.log"

    tmp_fd, tmp_log_name = tempfile.mkstemp()
    os.close(tmp_fd)
    TMP_LOG = Path(tmp_log_name)


def setup_output():
    """
    Never fail on text the terminal or locale cannot show; escape it instead.
    """
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")


def display(value) -> str:
    """
    Return a name as text for one output line, with control characters escaped.
    """
    return re.sub(
        r"[\x00-\x1f\x7f-\x9f]",
        lambda match: f"\\x{ord(match.group()):02x}",
        str(value),
    )


def write_tmp(message: str):
    """
    Write a line to the temporary log file.
    """
    with TMP_LOG.open("a", encoding="utf-8", errors="backslashreplace") as logfile:
        logfile.write(message + "\n")


def print_and_log(message: str = ""):
    """
    Print to stdout and also write to the temporary log.
    """
    print(message)
    write_tmp(message)


def remove_tmp_log():
    """
    Remove temporary log file if it still exists.
    """
    try:
        TMP_LOG.unlink()
    except OSError:
        pass


def save_error_log(exit_code: int):
    """
    Save the temporary log as a timestamped error log next to the script.
    """
    write_tmp(f"Exit code: {exit_code}")

    try:
        shutil.move(str(TMP_LOG), str(LOG_FILE))
    except OSError as error:
        print(f"Failed to save error log: {error}", file=sys.stderr)


# =============================================================================
# Cleanup and signal handling
# =============================================================================

def clean_up():
    """
    Remove the lock file if this script instance holds the lock.

    The file is removed while the lock is still held. The system releases the
    lock itself when the process ends.
    """
    if LOCK_FD is not None:
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass


def signal_handler(signum, frame):
    """
    Handle SIGINT (Ctrl+C), SIGTERM and SIGHUP (terminal closed).

    sys.exit() triggers clean_up() through atexit, which removes the lock.
    print() is not used, because it fails if the signal interrupted a print().
    """
    message = f"Received signal {signum}, exiting."
    os.write(2, (message + "\n").encode())
    write_tmp(message)
    save_error_log(1)
    sys.exit(1)


atexit.register(clean_up)


# =============================================================================
# Lock file handling
# =============================================================================

def default_lock_key(folder: Path) -> str:
    """
    Return a lock key that is the same for every run on the same folder.
    """
    real_folder = os.fsencode(os.path.realpath(folder))
    return "folder-" + hashlib.sha256(real_folder).hexdigest()[:16]


def acquire_lock(key: str) -> bool:
    """
    Take the lock for key. Return False if another instance holds it.

    The lock belongs to the process, not to the file: the system releases it
    even after kill -9 or a crash, so a leftover file never blocks a later run.
    """
    global LOCK_FILE
    global LOCK_FD

    LOCK_FILE = LOCK_DIR / f"cleanup-old-files-{key}.lock"
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

    while True:
        try:
            fd = os.open(LOCK_FILE, flags | os.O_CREAT, 0o644)
        except PermissionError:
            # Linux refuses O_CREAT on another user's file in /tmp.
            fd = os.open(LOCK_FILE, flags)

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False

        # A finishing run may have removed the file just before it was locked.
        try:
            if os.path.samestat(os.fstat(fd), os.lstat(LOCK_FILE)):
                LOCK_FD = fd
                return True
        except FileNotFoundError:
            pass

        os.close(fd)


def acquire_lock_or_exit(key: str):
    """
    Take the lock, or exit with an error if that is not possible.
    """
    try:
        acquired = acquire_lock(key)
    except OSError as error:
        print_and_log("Failed to create lock file, exiting.")
        print_and_log(f"Error: {error}")
        save_error_log(1)
        sys.exit(1)

    if not acquired:
        remove_tmp_log()
        print(
            f"Another instance is already running with lock key '{display(key)}'. "
            "Nothing was deleted by this run.",
            file=sys.stderr,
        )
        sys.exit(1)


# =============================================================================
# Size parsing and formatting
# =============================================================================

def parse_size(size_text: str) -> int:
    """
    Convert a human-readable size string to bytes.

    Supported examples:
        500G
        500GB
        500GiB
        2T
        2TB
        100M
        100MB
        123456789

    Units are binary, so:
        1G = 1024 MiB
    """
    text = size_text.strip().upper()

    units = {
        "K": 1024,
        "KB": 1024,
        "KIB": 1024,
        "M": 1024 ** 2,
        "MB": 1024 ** 2,
        "MIB": 1024 ** 2,
        "G": 1024 ** 3,
        "GB": 1024 ** 3,
        "GIB": 1024 ** 3,
        "T": 1024 ** 4,
        "TB": 1024 ** 4,
        "TIB": 1024 ** 4,
        "P": 1024 ** 5,
        "PB": 1024 ** 5,
        "PIB": 1024 ** 5,
    }

    for unit, multiplier in sorted(units.items(), key=lambda item: len(item[0]), reverse=True):
        if text.endswith(unit):
            number = text[:-len(unit)].strip()
            if not number:
                raise ValueError(f"Missing number before unit in size: {size_text}")
            return int(float(number) * multiplier)

    return int(float(text))


def format_size(num_bytes: int) -> str:
    """
    Format bytes as a human-readable binary size.
    """
    size = float(num_bytes)

    for unit in ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]:
        if size < 1024 or unit == "PiB":
            return f"{size:.2f} {unit}"
        size /= 1024


# =============================================================================
# Filesystem and folder usage
# =============================================================================

def get_filesystem_id(folder: Path) -> str:
    """
    Return an identifier of the filesystem that holds folder.

    Uses the kernel's mount table where available, because btrfs subvolumes
    have different device numbers although they share the same space.
    """
    fd = os.open(folder, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)

    try:
        device = os.fstat(fd).st_dev

        if device not in FILESYSTEM_IDS:
            FILESYSTEM_IDS[device] = f"{os.major(device)}:{os.minor(device)}"

            try:
                fd_info = Path(f"/proc/self/fdinfo/{fd}").read_text()
                mount_id = re.search(r"^mnt_id:\s*(\d+)", fd_info, re.MULTILINE).group(1)

                for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
                    fields = line.split()

                    if fields[0] == mount_id.encode():
                        FILESYSTEM_IDS[device] = fields[2].decode()
            except (OSError, AttributeError):
                pass

        return FILESYSTEM_IDS[device]
    finally:
        os.close(fd)


def is_on_filesystem(folder: Path, filesystem: str) -> bool:
    """
    Return True if folder can be opened and is on the given filesystem.
    """
    try:
        return get_filesystem_id(folder) == filesystem
    except OSError:
        return False


def get_mount_usage(mount: Path):
    """
    Return usage of the filesystem containing mount, or None if unavailable.

    Returns:
        tuple[int, int]
        used bytes, total bytes
    """
    try:
        usage = shutil.disk_usage(mount)
    except OSError:
        return None

    if usage.total <= 0:
        return None

    return usage.used, usage.total


def walk_files(folder: Path, filesystem=None):
    """
    Yield path and file information for every regular file below folder.

    Symbolic links are never followed or returned. If filesystem is given,
    folders on any other filesystem are skipped.
    """
    for root, dirs, files in os.walk(folder):
        root_path = Path(root)

        if filesystem is not None:
            dirs[:] = [name for name in dirs if is_on_filesystem(root_path / name, filesystem)]

        for filename in files:
            file_path = root_path / filename

            try:
                info = file_path.lstat()
            except OSError:
                continue

            if stat.S_ISREG(info.st_mode):
                yield file_path, info


def get_folder_size(folder: Path, filesystem=None) -> int:
    """
    Return total size of regular files below folder.
    """
    return sum(info.st_size for _, info in walk_files(folder, filesystem))


# =============================================================================
# Oldest file handling
# =============================================================================

def unlink_inside(folder: Path, file_path: Path, info: os.stat_result):
    """
    Delete file_path, guaranteed to be inside folder.

    Every folder on the way is opened without following symbolic links, so a
    folder that is swapped for a link after the scan cannot redirect the
    deletion. The file must still be the one that was scanned.
    """
    *folders, filename = file_path.relative_to(folder).parts
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)

    try:
        for name in folders:
            next_directory = os.open(
                name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
            )
            os.close(directory)
            directory = next_directory

        current = os.stat(filename, dir_fd=directory, follow_symlinks=False)

        if not os.path.samestat(current, info) or current.st_mtime_ns != info.st_mtime_ns:
            raise FileNotFoundError("The file was replaced or changed after the scan")

        os.unlink(filename, dir_fd=directory)
    finally:
        os.close(directory)


def delete_oldest_file(folder: Path, filesystem=None):
    """
    Delete the file with the oldest modification time below folder.

    Returns the disk space the file used, or None if the file disappeared or
    changed after the scan. Exits with an error if there is nothing to delete or it fails.
    """
    oldest = min(
        walk_files(folder, filesystem),
        key=lambda item: item[1].st_mtime_ns,
        default=None,
    )

    if oldest is None:
        print_and_log("Limits are still exceeded, but the folder has no more files to delete.")
        save_error_log(1)
        sys.exit(1)

    file_path, info = oldest
    print(f"Deleting oldest file: {display(file_path)}")

    try:
        unlink_inside(folder, file_path, info)
    except FileNotFoundError:
        print("The file disappeared or changed in the meantime. Looking again.")
        return None
    except OSError as error:
        print_and_log(f"Failed to delete file: {display(file_path)}")
        print_and_log(f"Error: {error.strerror}")
        save_error_log(1)
        sys.exit(1)

    return info.st_blocks * 512


# =============================================================================
# Argument parsing
# =============================================================================

def existing_folder(text: str) -> Path:
    """
    Convert an option value to a path. Refuse empty text and missing folders.
    """
    if not text:
        raise argparse.ArgumentTypeError("the path is empty")

    if not os.path.isdir(text):
        raise argparse.ArgumentTypeError(f"not a directory: {display(text)}")

    return Path(text)


def lock_key(text: str) -> str:
    """
    Validate a lock key: any language, but usable as part of a file name.
    """
    if not text or "/" in text or display(text) != text or len(os.fsencode(text)) > 200:
        raise argparse.ArgumentTypeError(
            "use 1 to 200 bytes of text without '/' or control characters"
        )

    return text


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Delete the oldest files in one folder until the folder size, mount "
            "usage and/or mount used size is within the configured limits. Files "
            "outside --folder are never deleted."
        )
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )

    parser.add_argument(
        "--folder",
        type=existing_folder,
        required=True,
        help="Folder to delete the oldest files from, including its subfolders",
    )

    parser.add_argument(
        "--mount",
        type=existing_folder,
        help=(
            "Mount point/filesystem to check, for example /storage. It is only "
            "measured; --folder must be on the same filesystem"
        ),
    )

    parser.add_argument(
        "--max-mount-usage",
        type=int,
        help="Maximum allowed mount usage percentage, for example 90",
    )

    parser.add_argument(
        "--max-mount-size",
        type=str,
        help="Maximum allowed used size on the mount/filesystem, for example 500G",
    )

    parser.add_argument(
        "--max-folder-size",
        type=str,
        help="Maximum allowed folder size, for example 500G, 2T, 100GB",
    )

    parser.add_argument(
        "--max-cycles",
        type=int,
        required=True,
        help="Maximum number of files to delete in one run",
    )

    parser.add_argument(
        "--lock-key",
        type=lock_key,
        help=(
            "Name of the lock. Runs with the same key cannot run at the same time. "
            "Default: a key made from --folder, so different folders never block "
            "each other"
        ),
    )

    args = parser.parse_args()

    if args.max_cycles < 1:
        parser.error("--max-cycles must be 1 or higher")

    if args.max_mount_usage is not None and args.mount is None:
        parser.error("--max-mount-usage requires --mount")

    if args.max_mount_size is not None and args.mount is None:
        parser.error("--max-mount-size requires --mount")

    if os.path.realpath(args.folder) == "/":
        parser.error("--folder must not be the root folder /")

    if args.max_mount_usage is not None:
        if args.max_mount_usage < 0 or args.max_mount_usage > 100:
            parser.error("--max-mount-usage must be between 0 and 100")

    if args.max_mount_size is not None:
        try:
            args.max_mount_size_bytes = parse_size(args.max_mount_size)
        except (ValueError, OverflowError):
            parser.error(f"Invalid --max-mount-size value: {args.max_mount_size}")

        if args.max_mount_size_bytes < 1:
            parser.error("--max-mount-size must be larger than 0")
    else:
        args.max_mount_size_bytes = None

    if args.max_folder_size is not None:
        try:
            args.max_folder_size_bytes = parse_size(args.max_folder_size)
        except (ValueError, OverflowError):
            parser.error(f"Invalid --max-folder-size value: {args.max_folder_size}")

        if args.max_folder_size_bytes < 1:
            parser.error("--max-folder-size must be larger than 0")
    else:
        args.max_folder_size_bytes = None

    has_mount_trigger = (
        args.max_mount_usage is not None
        or args.max_mount_size_bytes is not None
    )
    has_folder_trigger = args.max_folder_size_bytes is not None

    if not has_mount_trigger and not has_folder_trigger:
        parser.error(
            "No cleanup limit configured. Use at least one of "
            "--max-mount-usage, --max-mount-size, or --max-folder-size"
        )

    # Deleting can only bring the mount within its limits if the folder uses
    # space on that same filesystem. Otherwise files would be lost for nothing.
    args.filesystem = None

    if has_mount_trigger:
        args.filesystem = get_filesystem_id(args.mount)

        if get_filesystem_id(args.folder) != args.filesystem:
            parser.error(
                "--folder is not on the same filesystem as --mount, so deleting its "
                "files would not free space there. Use the --mount that holds the folder"
            )

    if args.lock_key is None:
        args.lock_key = default_lock_key(args.folder)

    return args


# =============================================================================
# Cleanup condition check
# =============================================================================

def used_percent(used: int, total: int) -> int:
    """
    Return the used percentage, rounded up.
    """
    return math.ceil((used / total) * 100)


def is_mount_over_limit(args, used: int, total: int) -> bool:
    """
    Return True if the given usage exceeds a configured mount limit.
    """
    if args.max_mount_usage is not None and used_percent(used, total) > args.max_mount_usage:
        return True

    return args.max_mount_size_bytes is not None and used > args.max_mount_size_bytes


def read_mount_usage_or_exit(args):
    """
    Return used and total bytes of the mount, or exit with an error.
    """
    usage = get_mount_usage(args.mount)

    if usage is None:
        print_and_log(f"Could not determine disk usage. Check mount path: {display(args.mount)}")
        save_error_log(1)
        sys.exit(1)

    return usage


def print_mount_usage(args, used: int, total: int):
    """
    Show the current mount usage next to the configured limits.
    """
    if args.max_mount_usage is not None:
        print(f"Mount usage: {used_percent(used, total)}% limit: {args.max_mount_usage}%")

    if args.max_mount_size_bytes is not None:
        print(
            f"Mount used size: {format_size(used)} "
            f"limit: {format_size(args.max_mount_size_bytes)}"
        )


def is_folder_over_limit(args) -> bool:
    """
    Show the folder size and return True if it exceeds the configured limit.
    """
    if args.max_folder_size_bytes is None:
        return False

    folder_size = get_folder_size(args.folder, args.filesystem)
    print(
        f"Folder size: {format_size(folder_size)} "
        f"limit: {format_size(args.max_folder_size_bytes)}"
    )
    return folder_size > args.max_folder_size_bytes


def wait_for_release(args, free_before: int, freed: int):
    """
    Wait until the filesystem reports the space of deleted files as free.

    Returns when the mount is within its limits, or after SETTLE_SECONDS. Exits
    with an error if less than a tenth of the space came back by then, because
    deleting more files would destroy data without helping. Free space is compared,
    not used space, because ZFS lowers the latter even if a snapshot keeps the data.
    """
    print("Enough files are deleted. Waiting for the filesystem to release the space.")
    deadline = time.monotonic() + SETTLE_SECONDS

    while True:
        used, total = read_mount_usage_or_exit(args)

        if not is_mount_over_limit(args, used, total):
            return

        if time.monotonic() >= deadline:
            break

        time.sleep(1)

    if (total - used) - free_before < freed / 10:
        print_and_log(
            f"Stopped: {format_size(freed)} was deleted, but the filesystem did not "
            "release the space. Snapshots, hard links or programs with open files may "
            "still hold it. No more files are deleted."
        )
        save_error_log(1)
        sys.exit(1)


# =============================================================================
# Main program
# =============================================================================

def main():
    setup_output()
    args = parse_args()

    setup_logging()

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        # Keep signals ignored that the caller chose to ignore, as nohup does.
        if signal.getsignal(signum) != signal.SIG_IGN:
            signal.signal(signum, signal_handler)

    acquire_lock_or_exit(args.lock_key)

    print_and_log()
    print_and_log(f"DELETE OLD FILES {VERSION}")
    print_and_log(f"Cleanup folder     : {display(args.folder)}")
    print_and_log(f"Max delete cycles  : {args.max_cycles}")
    print_and_log(f"Lock key           : {args.lock_key}")

    if args.mount is not None:
        print_and_log(f"Mount check        : {display(args.mount)}")

    if args.max_mount_usage is not None:
        print_and_log(f"Max mount usage    : {args.max_mount_usage}%")

    if args.max_mount_size_bytes is not None:
        print_and_log(f"Max mount size     : {format_size(args.max_mount_size_bytes)}")

    if args.max_folder_size_bytes is not None:
        print_and_log(f"Max folder size    : {format_size(args.max_folder_size_bytes)}")

    print_and_log()

    cycles = 0
    usage_before = None
    freed = 0

    while True:
        mount_over = False

        if args.filesystem is not None:
            used, total = read_mount_usage_or_exit(args)
            print_mount_usage(args, used, total)
            mount_over = is_mount_over_limit(args, used, total)

            if usage_before is None:
                usage_before = used, total

        folder_over = is_folder_over_limit(args)

        if not mount_over and not folder_over:
            print("Cleanup limits are OK. Done.")
            remove_tmp_log()
            sys.exit(0)

        # The mount still looks too full, but the files deleted so far are
        # enough once their space is released. Do not delete more until then.
        if (
            not folder_over
            and freed
            and not is_mount_over_limit(args, usage_before[0] - freed, usage_before[1])
        ):
            wait_for_release(args, usage_before[1] - usage_before[0], freed)
            usage_before = None
            freed = 0
            continue

        if cycles >= args.max_cycles:
            print(
                f"Reached max cycles ({args.max_cycles}) "
                "but one or more cleanup limits are still exceeded."
            )
            remove_tmp_log()
            sys.exit(0)

        released = delete_oldest_file(args.folder, args.filesystem)

        if released is None:
            continue

        freed += released
        cycles += 1
        print(f"Deleted files this run: {cycles}")
        print()


if __name__ == "__main__":
    main()
