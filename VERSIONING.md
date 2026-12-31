# Version history

Versions use `MAJOR.MINOR.PATCH` and go up by 0.0.1 per release (`0.0.99` is followed by `0.1.0`).
Versions 1.05 and 1.06 used an older two-part format. Entries for them are based on the Git history; nothing earlier is recorded there.

## 1.0.10 - 2026-12-31

The cleanup script works exactly as in 1.0.9. This release changes the virtual machine tests.

Added:

- `tests/vm/vm.sh run --reuse`: this chat keeps a prepared virtual machine, and each run starts from a clean copy of it. Without the option nothing changes.
- `tests/vm/vm.sh delete`: deletes the virtual machines this chat kept.
- `tests/test_vm_script.py`: simulated tests of `vm.sh`.

Changed:

- `vm.sh clean` refuses while a virtual machine from this project is running or being prepared, and when another chat keeps one there. It used to delete the disks of a running virtual machine.

Fixed:

- Ctrl+C or a stop request did not stop the virtual machine: it ran on until its tests were finished. It now stops at once, also when the script is killed.
- When two runs ended at the same time, one could read the other's result.

## 1.0.9 - 2026-12-31

The cleanup script works exactly as in 1.0.8. This release changes the tests.

Added:

- `tests/simulator.py`: simulated ext4, XFS, btrfs and ZFS, so the tests in `tests/` check these filesystems with only Python. A guard blocks changes outside the test folder, other programs and network use.
- `tests/test_simulator.py`: tests of that guard.

Changed:

- All tests in `tests/` write only to `tests/.work/`. They used the system's temporary folder before.
- The virtual machine tests are a separate, optional run: `tests/vm/vm.sh run`. They were in `tests/sandbox/`.
- Images, downloads and temporary files of the virtual machine are in `.work/vm/`. An old `.sandbox/` folder can be deleted.

Removed:

- `sandbox.sh quick`. The simulated tests replace it and need no extra program.

## 1.0.8 - 2026-12-31

Compatibility (check your scheduled jobs):

- `--folder` is now always required. `--mount` alone used to delete from the whole mount; it now stops with exit code 2.
- A mount limit with `--folder` on another filesystem stops with exit code 2.
- If another instance holds the same lock, the script exits with code 1 and a message. It used to exit silently with code 0.
- The lock file has a new name. Make sure no 1.0.7 or older run is active while updating; an old lock file in `/tmp` can then be deleted.

Added:

- `--lock-key`, so separate jobs can run at the same time. The default key is made from `--folder`.
- Sandbox and KVM virtual machine for all tests in `tests/sandbox/`.

Fixed:

- Too many files were deleted on btrfs and ZFS, up to every file in the folder, because these report freed space late. The script now waits for the space, and stops if snapshots or open files keep it in use.
- A run ended by `kill -9` or a crash blocked all later runs, which reported success without deleting anything.
- File names that the terminal's language setting could not show crashed the script before deletion, on every run.
- A file that disappears or changes during cleanup no longer stops the run.
- Ctrl+C or SIGTERM while text was being printed could crash the signal handling. SIGHUP is now handled as well.
- `inf` as a size gives a normal error message.

Security and safety:

- Files are deleted through verified folders, so a subfolder swapped for a symbolic link cannot redirect a deletion outside `--folder`.
- Symbolic links are no longer counted or deleted.
- `/` and an empty path are refused as `--folder`.
- Control characters in file names are escaped in output and logs.
- With a mount limit, subfolders on another filesystem are left alone.

## 1.0.7 - 2026-12-31

Clean-up release. Command-line options, limits, deletion order, lock file and exit codes are unchanged from 1.06.

Added:

- `--version` option.
- Automated tests in `tests/`, `.gitignore`, `VERSIONING.md` and `commented_code_map.md`.

Removed (code that had no effect):

- Checks for a missing temporary log, left over from when logging was set up differently.
- Unreachable last line in `format_size()`.
- Total and free bytes returned by `get_mount_usage()` but never used.
- Log lines written immediately before the log was deleted.
- Existence checks before deleting or moving the script's own lock and log files, where failure is already handled.

Changed:

- The start-up summary uses `print_and_log()` instead of repeating every line for screen and log.
- The version number is now written as three parts.

Fixed:

- After a signal, the lock file was removed twice. If another run started between the two removals, its lock could be deleted. The lock is now removed once.

Documentation:

- README states that there is no configuration file, documents `--version`, `--help` and that `--max-cycles` is required, and shows how the repository file name maps to the installed command name.
- Repeated disclaimer text at the end of the README replaced by one liability section.

## 1.06 - 2026-05-19

- Added `--max-mount-size`, and the `P`, `PB` and `PiB` size units.
- `--mount` can be used without `--max-mount-usage`; at least one limit is required.
- Arguments are checked before the log and lock files are created.
- Reaching the maximum number of cycles is shown on screen.
- Clearer error messages for size values, lock creation and saving the error log.

## 1.05 - 2026-05-19

- First version in this repository: deletes the oldest files first, based on mount usage percentage and/or folder size.
