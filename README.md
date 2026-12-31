# Delete Oldest Files Cleanup Script

A Python 3 cleanup script that deletes the **oldest files first** until one or more configured storage limits are below the wanted threshold.

This is useful for CCTV/video recording folders, temporary storage, cache folders, or other directories where old files should be removed automatically.

---

## ⚠️ WARNING — DESTRUCTIVE SCRIPT

This script **deletes files permanently**.

There is no recycle bin, trash folder, or undo function.

By using this script, **you accept full responsibility for any damage, data loss, misconfiguration, accidental deletion, or other problems caused by running it**.

The author, contributors, and anyone providing examples are **not responsible** for lost data or damage.

Always test carefully before using it on important data.

Recommended before real use:

- Test on a dummy folder first
- Use a small test dataset
- Check your paths carefully
- Make sure you understand what folder the script deletes files from
- Make backups of important data

⚠️ AI-assisted / vibe-coded experimental software. Use at your own risk.

## Disclaimer

This project is AI-assisted / vibe-coded software created as a hobby project. It has not been professionally audited and may contain bugs, unsafe behavior, data-loss issues, security problems, or incorrect assumptions.

You are responsible for reviewing the code, testing it in a safe environment, making backups, and understanding what it does before using it on real data. The author is not responsible for damage, data loss, broken systems, security issues, or other problems caused by using this software.

## Data Loss Warning

This application can perform destructive operations, including deleting files, and backup data. keep a separate working backup.

---

## Features

- Deletes the **oldest files first**
- Works recursively through subfolders
- Can clean based on mount usage percentage
- Can clean based on mount used size
- Can clean based on folder size
- Can use multiple limits at the same time
- Deletes only inside the chosen folder, never elsewhere
- Handles file and folder names in any language or encoding
- Understands that btrfs and ZFS release deleted space with a delay
- Cleans when **any configured limit** is exceeded
- Stops after a configured maximum number of deleted files
- Uses lock keys: the same job never runs twice at once, while different jobs can run side by side
- Intended for cron or systemd timer usage
- Requires only Python 3 and the standard library

---

## Important Safety Behavior

The script separates:

1. **What triggers cleanup**
2. **Where files are deleted from**

`--folder` is always required, and it is the **only** place files are deleted from, including its subfolders. `--mount` is only measured.

- The oldest file is always deleted first, no matter which subfolder it is in.
- Symbolic links are not followed, counted or deleted.
- With a mount limit, `--folder` must be on the same filesystem as `--mount`. Otherwise deleting could never help, so the script stops before deleting anything. Subfolders on another filesystem are then left alone too.
- `/` and an empty path are refused as `--folder`.

Example:

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --mount /storage \
  --max-mount-usage 90 \
  --max-mount-size 500G \
  --folder /storage/cctv \
  --max-folder-size 500G \
  --max-cycles 10
```

This checks:

- `/storage` usage percentage
- `/storage` used size
- `/storage/cctv` folder size

But it deletes files only from:

```text
/storage/cctv
```

---

## How It Works

The script checks whether cleanup is needed.

Cleanup can be triggered by:

1. A mount point being over a usage percentage
2. A mount point/filesystem having more used space than allowed
3. A folder being over a maximum size
4. Any combination of the above

When cleanup is needed, the script scans the cleanup folder and deletes the single oldest file it can find.

It then checks the limits again and repeats until:

- All configured limits are OK
- The maximum delete cycle count is reached
- No deletable files are found
- An error occurs

### btrfs, ZFS and snapshots

btrfs and ZFS report deleted space as free only after a delay. When enough files are deleted, the script waits up to 60 seconds for the space to appear before it decides whether more must go.

If the space does not come back, something still holds it: usually a **snapshot**, sometimes a hard link or a program with the file open. The script then stops with exit code `1` instead of deleting more files for nothing. Remove old snapshots or shorten their retention to free the space.

Do not keep snapshots inside `--folder`. Read-only snapshots cannot be deleted from, and they are counted as part of the folder size.

On ZFS every dataset is its own filesystem, so `--mount` must be the dataset that holds `--folder`. `--max-mount-size` then looks at the size of that dataset without its snapshots, so the pool itself can still be full.

---

## Important Behavior

The script deletes files based on **modification time**.

That means “oldest” means the oldest file according to file `mtime`.

It does **not** use:

- Filename date
- Folder name
- Creation date
- Camera name
- File extension

Example:

```text
/storage/cctv/camera1/newer-file.mp4
/storage/cctv/camera2/oldest-file.mp4
/storage/cctv/camera3/archive/second-oldest-file.mp4
```

If `oldest-file.mp4` has the oldest modification time, it will be deleted first, even though it is in another folder.

---

## Requirements

- Python 3
- Linux
- Permission to read the folder tree
- Permission to delete files from the cleanup folder

No external Python packages are required.

---

## Installation

The script in this repository is named `DeleteOldFiles-MountOrDir.py`. Install it, executable, under the command name used in the rest of this README:

```bash
sudo install -m 755 DeleteOldFiles-MountOrDir.py /usr/local/sbin/delete_oldest_files_cleanup.py
```

---

## Configuration

There is no configuration file. Every setting is a command-line option, listed below.

---

## Usage

```bash
delete_oldest_files_cleanup.py [options]
```

---

## Options

| Option | Description |
|---|---|
| `--folder` | **Required.** Folder to delete the oldest files from, including its subfolders |
| `--mount` | Mount point/filesystem to measure, for example `/storage`. Must hold `--folder` |
| `--max-mount-usage` | Maximum allowed mount usage percentage, for example `90` |
| `--max-mount-size` | Maximum allowed used size on the mount/filesystem, for example `500G` |
| `--max-folder-size` | Maximum allowed folder size, for example `500G` |
| `--max-cycles` | **Required.** Maximum number of files to delete in one run, `1` or higher |
| `--lock-key` | Name of the lock, see [Lock Keys](#lock-keys). Default: a key made from `--folder` |
| `--version` | Show the script version and exit |
| `-h`, `--help` | Show the built-in help and exit |

At least one cleanup limit is required:

- `--max-mount-usage`
- `--max-mount-size`
- `--max-folder-size`

---

## Example: Clean by Mount Usage Percentage

Delete the oldest files under `/storage/cctv` until `/storage` is at or below `90%` usage.

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --mount /storage \
  --max-mount-usage 90 \
  --folder /storage/cctv \
  --max-cycles 1000
```

---

## Example: Clean by Mount Used Size

Delete the oldest files under `/storage/cctv` until the filesystem `/storage` has at most `500G` used.

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --mount /storage \
  --max-mount-size 500G \
  --folder /storage/cctv \
  --max-cycles 1000
```

---

## Example: Clean by Folder Size

Delete oldest files under `/storage/cctv` until that folder is at or below `500G`.

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --folder /storage/cctv \
  --max-folder-size 500G \
  --max-cycles 1000
```

Files are deleted from:

```text
/storage/cctv
```

---

## Example: Clean by Mount Usage or Folder Size

Delete oldest files under `/storage/cctv` if either:

- `/storage` is above `90%`
- `/storage/cctv` is above `500G`

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --mount /storage \
  --max-mount-usage 90 \
  --folder /storage/cctv \
  --max-folder-size 500G \
  --max-cycles 1000
```

Files are deleted from:

```text
/storage/cctv
```

Not from the whole mount.

---

## Example: Use All Limits Together

Delete oldest files under `/storage/cctv` when **any** configured limit is exceeded:

- `/storage` is above `90%`
- `/storage` has more than `500G` used
- `/storage/cctv` is larger than `500G`

Cleanup continues until **all** configured limits are met.

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --mount /storage \
  --max-mount-usage 90 \
  --max-mount-size 500G \
  --folder /storage/cctv \
  --max-folder-size 500G \
  --max-cycles 10
```

This deletes at most:

```text
10 files per script run
```

It does **not** delete 10 files at once. It deletes one oldest file, checks the limits again, then continues if cleanup is still needed.

---

## Supported Size Formats

Examples:

```text
500G
500GB
500GiB
2T
2TB
100M
100MB
123456789
```

Sizes are interpreted as binary units using powers of 1024.

Example:

```text
1G = 1024 MiB
```

---

## Cron Example

Run every 10 minutes:

```bash
crontab -e
```

Add:

```cron
*/10 * * * * /usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py --mount /storage --max-mount-usage 90 --max-mount-size 500G --folder /storage/cctv --max-folder-size 500G --max-cycles 10
```

---

## Cron Example With Only Error Mail

This sends normal output to `/dev/null`, but still lets errors go to cron mail:

```cron
*/10 * * * * /usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py --mount /storage --max-mount-usage 90 --max-mount-size 500G --folder /storage/cctv --max-folder-size 500G --max-cycles 10 > /dev/null
```

---

## Lock Keys

Runs with the same lock key cannot run at the same time. If the key is in use, the new run deletes nothing, reports `Another instance is already running` and exits with code `1`.

Without `--lock-key`, the key is made from `--folder`. The same folder is therefore never cleaned twice at once, and jobs for different folders never block each other.

Choose your own key to make jobs share a lock, or to keep them apart:

```bash
/usr/bin/python3 /usr/local/sbin/delete_oldest_files_cleanup.py \
  --folder /storage/cctv \
  --max-folder-size 500G \
  --max-cycles 100 \
  --lock-key cctv
```

A key can be in any language, up to 200 bytes, without `/` or control characters. Avoid different keys for the same folder: both runs would then delete at once.

The lock file is `/tmp/cleanup-old-files-KEY.lock`. It is removed when the script finishes, fails, is stopped with Ctrl+C or receives SIGTERM or SIGHUP. After `kill -9` or a power cut the file can remain, but the lock itself is released by the system, so the next run works normally.

---

## Logging

The script creates temporary logs while running.

On normal successful completion, the temporary log is removed.

On errors, a log file is saved next to the script. Not when another instance is running; that is only reported as an error message. Example:

```text
cleanup-error-2026-05-19_08-30-00.log
```

---

## Exit Codes

| Exit Code | Meaning |
|---|---|
| `0` | Finished normally |
| `1` | Error occurred, or another instance is running with the same lock key |
| `2` | Invalid arguments/configuration from `argparse` |

---

## Safety Notes

Before using this script for real CCTV recordings or important data, test with a small folder:

```bash
mkdir -p /tmp/cleanup-test/cam1
mkdir -p /tmp/cleanup-test/cam2
```

Create test files with different timestamps and confirm that the oldest files are deleted first.

Do **not** run this script against folders containing important files unless you are completely sure your options are correct.

---

## Tests

### Simulated tests

```bash
python3 -m unittest discover -s tests
```

These need only Python: no virtual machine, root, containers, extra packages or network. They take about 20 seconds.

The real script runs against small files in `tests/.work/`, while a simulator imitates ext4, XFS, btrfs and ZFS, including late release of space, snapshots, subvolumes and datasets. A guard stops the test if the script tries to change anything outside its test folder, start a program or use the network. The folder is removed afterwards.

### Virtual machine tests

Optional and separate. They repeat the important cases on real filesystems in a KVM virtual machine:

```bash
tests/vm/vm.sh run           # about 7 minutes, in a new virtual machine
tests/vm/vm.sh run --reuse   # keep a prepared one, to start faster next time
tests/vm/vm.sh delete        # delete what --reuse kept
tests/vm/vm.sh clean         # delete the image, packages and results too
```

See [tests/vm/README.md](tests/vm/README.md).

---

## License

Simplified BSD License, unless otherwise specified by the original author.

---

## ⚠️ Disclaimer / Liability

**Use this script at your own risk.**

The author takes **no responsibility or liability** for any data loss, service disruption, misconfiguration, service outage, missed backups, credential exposure, or other damage that may occur from using this script. That includes deleted files, lost recordings, wrong paths, bad cron jobs and misconfigured mount points.

Before running it in production, you **must**:

- Read the entire source code.
- Understand exactly what it does (and what it does _not_ do).
- Review and adapt it to your own environment.
- Test it carefully in a non-production setup.

By using this script, **you accept full responsibility** for its effects.
