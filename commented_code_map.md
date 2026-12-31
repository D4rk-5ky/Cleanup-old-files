# Code map

Describes the current version. For history, see `VERSIONING.md`.

## Files

| File | Purpose |
|---|---|
| `DeleteOldFiles-MountOrDir.py` | The whole application. Standard library only. |
| `tests/test_cleanup.py` | Simulated tests of the script. Need only Python. |
| `tests/simulator.py` | Simulated filesystems, and the guard that keeps tests in their own folder. |
| `tests/test_simulator.py` | Tests of the guard. |
| `tests/test_vm_script.py` | Simulated tests of `tests/vm/vm.sh`. |
| `tests/vm/vm.sh` | Optional: starts all tests in a virtual machine, new or kept by the same chat. |
| `tests/vm/guest.sh` | Runs the tests inside the virtual machine. |
| `tests/vm/test_filesystems.py` | Tests on real ext4, XFS, btrfs and ZFS, only in the virtual machine. |
| `tests/vm/README.md` | What the virtual machine tests create, cover and do not cover. |
| `README.md` | Installation, options, examples and warnings. |
| `VERSIONING.md` | Version history. |
| `.gitignore` | Keeps logs, lock files, test data and local settings out of Git. |

## Configuration and credentials

There is no configuration file and no environment variable of its own; every setting is a command-line option. The script uses no credentials, starts no subprocesses and makes no network connections. Python's `tempfile` chooses the folder for the temporary log and honours `TMPDIR`.

## Execution flow

1. `main()` calls `setup_output()` and `parse_args()`. Invalid input stops here with exit code 2, before any file is created.
2. `setup_logging()` creates the temporary log, then the signal handlers are installed. They depend on this order.
3. `acquire_lock_or_exit()` takes the lock for the lock key.
4. The settings are written to screen and log.
5. Loop: measure the mount and folder. If all limits are met, finish. If the files deleted so far are enough but the mount does not show it yet, `wait_for_release()`. Otherwise `delete_oldest_file()`. Everything is measured again after each deletion.
6. On exit, `clean_up()` removes the lock file through `atexit`.

## Module values

- `VERSION`: shown by `--version` and in the start-up summary.
- `LOCK_DIR`: folder for lock files, `/tmp`.
- `SETTLE_SECONDS`: longest wait for deleted space to be released.
- `LOCK_FILE`, `LOCK_FD`: path and open file of the lock. `LOCK_FD` is set only while this run holds it.
- `TMP_LOG`, `LOG_FILE`: set by `setup_logging()`.
- `FILESYSTEM_IDS`: remembers the filesystem of each device number, so the mount table is read once per device.

## Functions in `DeleteOldFiles-MountOrDir.py`

### Output and logging

- `setup_logging()`: creates a private temporary log with `mkstemp` and works out the timestamped error-log name next to the script.
- `setup_output()`: makes the screen output escape characters that the language setting cannot show, instead of crashing.
- `display(value)`: escapes control characters in names, so a file name cannot fake log lines or control the terminal. Used for output only; the real name is used for deletion.
- `write_tmp(message)`: appends one line to the temporary log.
- `print_and_log(message)`: writes a line to both the screen and the temporary log.
- `remove_tmp_log()`: deletes the temporary log after a normal run. A failure here is harmless and ignored.
- `save_error_log(exit_code)`: adds the exit code and moves the temporary log next to the script. Reports to stderr if that fails.

Names of deleted files and the current usage are printed only, not logged. A file that could not be deleted is logged by name.

### Lock and signals

- `clean_up()`: removes the lock file if this run holds the lock.
- `signal_handler(signum, frame)`: for SIGINT, SIGTERM and SIGHUP, saves the error log and exits with code 1. Writes directly to stderr, because `print()` may be what was interrupted.
- `default_lock_key(folder)`: makes a key from the real path of the folder, so links to the same folder give the same key.
- `acquire_lock(key)`: opens the lock file without following links and locks it with `flock`. The system releases this lock when the process ends for any reason. Checks that the file was not removed by a finishing run in the meantime. Returns false if another run holds it.
- `acquire_lock_or_exit(key)`: exits with code 1 if another instance runs, or if the lock file cannot be used.

### Sizes and usage

- `parse_size(size_text)`: converts text such as `500G` to bytes, using powers of 1024. Raises `ValueError` or `OverflowError` for invalid text.
- `format_size(num_bytes)`: converts bytes to readable text, up to PiB.
- `get_filesystem_id(folder)`: identifies the filesystem of a folder from the kernel's mount table. Device numbers alone would make btrfs subvolumes look like separate filesystems.
- `is_on_filesystem(folder, filesystem)`: compares the above; false if the folder cannot be opened.
- `get_mount_usage(mount)`: returns used and total bytes, or `None` if they cannot be read.
- `walk_files(folder, filesystem)`: yields every regular file below the folder. The only place that searches for files, so size and deletion always agree. Skips links, and skips other filesystems when a mount limit is used.
- `get_folder_size(folder, filesystem)`: adds up the sizes from `walk_files()`.

### Deleting

- `unlink_inside(folder, file_path, info)`: the only place that deletes data. Opens each subfolder in turn without following links, checks that the file is still the one scanned, and deletes it relative to the opened folder.
- `delete_oldest_file(folder, filesystem)`: picks the file with the oldest modification time and deletes it. Returns the disk space it used, or `None` if it disappeared or changed. Exits with code 1 if nothing is left or deletion fails.

### Control

- `existing_folder(text)`: validates `--folder` and `--mount`.
- `lock_key(text)`: validates `--lock-key`.
- `parse_args()`: defines and validates the options, converts sizes to bytes, and refuses a folder that is not on the mount's filesystem.
- `used_percent(used, total)`: percentage, rounded up.
- `is_mount_over_limit(args, used, total)`: compares any usage, measured or expected, with the mount limits.
- `read_mount_usage_or_exit(args)`: reads the usage, or exits with code 1.
- `print_mount_usage(args, used, total)`: shows usage and limits.
- `is_folder_over_limit(args)`: measures, shows and compares the folder size.
- `wait_for_release(args, free_before, freed)`: waits up to `SETTLE_SECONDS`. Exits with code 1 if less than a tenth of the deleted space became free, which means snapshots, hard links or open files hold it.
- `main()`: runs the flow above.

## Safety mechanisms

- Files are deleted only below `--folder`, which is required and cannot be `/`.
- `--max-cycles` is required and limits how many files one run can delete.
- At least one limit must be set.
- A mount limit is refused if the folder is on another filesystem.
- Deletion stops when it does not free space.
- Failure to delete stops the run with exit code 1 instead of moving on.

## Simulated tests

`python3 -m unittest discover -s tests` runs these. They write only to `tests/.work/`, which `tearDownModule()` removes when it is empty.

### `tests/simulator.py`

Runs as its own process: loads the real script, replaces its view of the system and calls its `main()`. The sources for the simulated behaviour are listed at the top of the file.

- `install_guard()`: registers a Python audit hook that ends the process with code 97 before it changes anything outside the work folder, starts a program or opens a network connection. `block()` reports the attempt, `is_inside()` resolves links, `guard()` checks each event.
- `Clock`: skips waiting time. `monotonic()` and `sleep()` replace those of Python's `time`.
- `Info`: a real stat result with some values replaced through `__getattr__()`.
- `Filesystem`: one simulated filesystem, set up by `__init__()`. `usage()` calculates total, used and free space, with late release, snapshots and other programs writing.
- `System`: the simulated computer. `deepest()` and `filesystem_of()` find the filesystem of a path. `disk_usage()`, `fstat()`, `lstat()`, `unlink()`, `read_text()` and `read_bytes()` replace the real functions. `install()` puts them in place.
- `swap_before_delete()`: imitates an attack in which a folder is swapped for a link, with its inner `swapped()`.
- `main()`: reads the arguments, redirects lock files and error logs to the work folder, and runs the script.

### `tests/test_cleanup.py`

- `CleanupTestCase`: shared base. `setUp()` makes the work folder; `make_file()` creates dated files; `environment()` gives a cron-like environment; `command()` builds the simulator command; `run_script()` runs it; `start_blocked_run()` starts a run that stays active; `remaining()` and `error_logs()` list results; `assert_clean_exit()` checks nothing is left behind.
- `DeletionTests`: `test_oldest_first_across_subfolders`, `test_nothing_deleted_at_the_limit`, `test_max_cycles_stops_deletion`, `test_mount_limits_delete_only_from_folder`, `test_mount_without_folder_is_refused`, `test_links_are_not_counted_followed_or_deleted`, `test_folder_swapped_for_link_cannot_redirect_deletion`.
- `SimulatedFilesystemTests`: `fill()`, `clean_mount()` and `assert_deleted()` are helpers. `test_size_limit_deletes_exactly_enough`, `test_percentage_limit_deletes_exactly_enough`, `test_snapshot_or_open_file_stops_deletion`, `test_zfs_snapshot_with_percentage_limit_stops_deletion`, `test_zfs_snapshot_with_size_limit_counts_the_dataset`, `test_other_programs_writing_meanwhile_is_not_an_error`, `test_folder_on_another_filesystem_is_refused`, `test_btrfs_subvolumes_belong_to_the_same_filesystem`, `test_other_disk_inside_the_folder`, `test_read_only_snapshot_inside_the_folder_is_reported`.
- `NameTests`: `test_every_name_is_deleted_in_every_locale`, `test_folder_option_with_undecodable_name`, `test_utf8_names_are_shown_unchanged`.
- `LockLogAndSignalTests`: `test_same_key_fails_and_other_key_runs`, `test_default_key_follows_the_folder`, `test_signals_remove_the_lock_and_save_a_log`, `test_run_after_kill_9_works_and_removes_the_leftover`, `test_link_in_place_of_the_lock_is_refused`, `test_two_keys_on_one_folder_do_not_fail_on_vanished_files`, `test_error_saves_log_with_settings_and_exit_code`.
- `CommandLineTests`: `test_script_starts_without_the_simulator`, `test_invalid_arguments_are_rejected`, `test_size_units`, `test_version_matches_history`, `test_every_option_is_documented`.

### `tests/test_simulator.py`

- `GuardTests`: `run_code()` runs one action in the simulator. `test_actions_outside_the_work_folder_are_blocked` and `test_normal_work_inside_the_folder_is_allowed`.

### `tests/test_vm_script.py`

Runs the real `vm.sh` with stand-ins for QEMU, `bwrap` and the download programs. Skipped without `bash` and util-linux.

- `wait_until`: polls a condition with a time limit.
- `VmScriptTests`: `setUp()` copies `vm.sh` to a small project with stand-in programs; `start()`, `vm()` and `start_waiting()` run it as a chosen chat; `started` and `machines` show what was started and what is left.
- `test_run_without_reuse_is_always_new_and_leaves_nothing`: the normal run keeps nothing.
- `test_a_chat_reuses_its_own_prepared_machine`: prepared once, then used without being changed.
- `test_chats_never_use_or_delete_each_others_machines`: two chats have separate machines; `delete` and `clean` respect that.
- `test_reuse_needs_a_known_chat`: no reuse without a valid chat name.
- `test_a_machine_prepared_differently_is_replaced`: a changed `guest.sh` prepares a new one.
- `test_clean_refuses_while_a_machine_is_running`: for every chat, with and without `--reuse`.
- `test_clean_refuses_a_folder_without_an_owner`: unknown owner means hands off.
- `test_stopping_the_script_stops_only_its_own_machine_at_once`: Ctrl+C, SIGTERM and SIGHUP, while another chat's machine keeps running.
- `test_after_a_forced_kill_only_the_same_chat_can_delete_the_rest`: the machine stops, and its folder is protected.
- `test_failures_are_reported_and_a_failed_preparation_is_not_kept`: failed tests and failed preparation.

## Virtual machine tests

### `tests/vm/vm.sh`

- `usage`: help text.
- `fail`: prints an error and stops.
- `need`: stops if a program is missing. Nothing is installed.
- `make_state`: creates `.work/vm/` with a marker file, takes the shared lock, and sends temporary files there; refuses a folder it did not create.
- `lock_state`: locks the marker file: shared for runs, exclusive for `clean`. The virtual machine inherits the lock, so it lasts as long as the machine.
- `list_vms`: lists the folders of active, kept and left-over virtual machines.
- `is_ours`: tells whether this chat made a virtual machine, from its `owner` file. No file means no.
- `remove_vm`: deletes one virtual machine of this chat, unless a run is using it.
- `new_run`: makes the folder of one run, with its `owner` file, locked.
- `end_run`: stops this script's own virtual machine by the process it started, and deletes its folder. Also runs after an error, Ctrl+C or a stop request.
- `fetch_image`: downloads the Ubuntu image and checks signature and checksum.
- `fetch_packages`: downloads signed packages with a private `apt` folder, never the system's.
- `boot`: creates temporary disks, copies the project in, and runs QEMU without a network card and with limited file access. Success requires a normal shutdown and an explicit exit code 0 from the guest.
- `prepare_kept`: finds this chat's prepared virtual machine, or makes it, with a signature of everything it was made from.
- `run_vm`: one complete run: checks, downloads, an optional kept virtual machine, the tests and the result.
- `delete_kept`: deletes this chat's virtual machines that are not in use.
- `clean`: deletes `.work/vm/`, only if the marker shows this script made it, nothing is running, and no other chat keeps a virtual machine there.

### `tests/vm/guest.sh`

- `refuse`: stops unless all checks prove this is the project's virtual machine.
- `prepare`: installs packages and locales. Skipped in a kept virtual machine, which already has them.
- `run`: runs one group of tests and remembers failures.

### `tests/vm/test_filesystems.py`

- `command()`: runs a system command and fails loudly.
- `RealFilesystemTests`: `create()` makes a filesystem and registers its removal; `fill()` writes dated files; `sync()` and `used()` give exact usage; `limit_for()` calculates a limit; `cleanup()` runs the script and checks exit code, tracebacks and the SHA-256 of a file outside the folder; `left()` lists what remains; `check_mount_limits()` is shared by `test_ext4`, `test_xfs`, `test_btrfs` and `test_zfs`.
- Special cases: `test_btrfs_snapshot_stops_deletion`, `test_zfs_snapshot_with_size_limit`, `test_zfs_snapshot_with_percentage_limit_stops_deletion`, `test_btrfs_subvolume_mounted_separately_is_accepted`, `test_zfs_child_dataset_needs_its_own_mount`, `test_other_disk_inside_the_folder`.
