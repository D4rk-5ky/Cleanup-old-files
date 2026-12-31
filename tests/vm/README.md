# Virtual machine tests

An optional second check on real filesystems. The simulated tests in `tests/` do not need it, and it can be run on its own.

| Command | What it does |
|---|---|
| `tests/vm/vm.sh run` | All tests in a new Ubuntu 26.04 (`resolute`) virtual machine |
| `tests/vm/vm.sh run --reuse` | The same tests, in a clean copy of a prepared virtual machine that this chat keeps |
| `tests/vm/vm.sh run noble` | The same with Ubuntu 24.04. `--reuse noble` is not tried yet |
| `tests/vm/vm.sh delete` | Deletes the virtual machines that this chat kept |
| `tests/vm/vm.sh clean` | Deletes `.work/vm/`, unless a virtual machine is in use or another chat keeps one there |

It does not need root and installs nothing on your computer. If a required program is missing, it says so and stops.

## Isolation

- The virtual machine has no network card.
- It gets a copy of the project and cannot write to the original.
- Its disks are image files. They are deleted after every run, also after Ctrl+C.
- The QEMU process can see only the virtual machine's own files, the system's programs (read-only) and `/dev/kvm`. This uses `bwrap`, a small program that limits what another program can reach. No Docker, Incus or other container service is used.
- Creating and destroying ZFS pools, btrfs filesystems, snapshots and mounts happens only on the virtual machine's two extra disks. `guest.sh` refuses to run anywhere else.

If a project needs Docker or Incus for its tests, install and run them in `guest.sh`, inside the virtual machine.

## Reuse

Without `--reuse`, every run makes a new virtual machine and deletes it afterwards. Use this for the final test of a release.

With `--reuse`, the first run also prepares a virtual machine that is kept: a turned-off disk with all packages installed, about 100 MB. Later runs start from it and skip that preparation. The kept disk is read-only and has no project files. Each run gets the current project files and writes to its own temporary copy, so nothing of an earlier test is left. It is prepared again when the packages, the Ubuntu image or `guest.sh` changed.

## Who may use and delete what

A kept virtual machine belongs to the chat that made it. Claude Code identifies the chat by itself; elsewhere, set `VM_CHAT` to a unique name, for example `VM_CHAT=my-test tests/vm/vm.sh run --reuse`.

- A chat only uses and deletes its own virtual machines. `delete` removes those; do this when the work in that chat is finished.
- `clean` deletes nothing while any virtual machine from this project is running or being prepared, or when another chat keeps one here. It then lists the folders, so you can delete them yourself if that chat is finished.
- Virtual machines outside this project's `.work/vm/` are never looked at, stopped or changed.
- Ctrl+C and a stop request end only the virtual machine of that run, at once. After a forced kill (`kill -9`) of the script its virtual machine stops too, but its folder `run.*` remains until the same chat uses `delete` or `clean`.

## What is created

Everything is in `.work/vm/` in the project folder, which Git ignores and release archives must leave out:

- `cache/`: the Ubuntu image and packages, about 1 GB per release.
- `results/`: the output of the last run per release.
- `kept/`: virtual machines kept with `--reuse`, one per chat and release.
- `tmp/` and `run.*/`: temporary files and the disks of the virtual machine that is running.

The only network use is the download on the first run, from `cloud-images.ubuntu.com` and `archive.ubuntu.com`. Ubuntu's signatures and checksums are verified. The packages are installed only inside the virtual machine.

## Requirements

These programs must already be installed: `qemu-system-x86_64`, `qemu-img`, `cloud-localds`, `bwrap`, `curl`, `gpgv` and `apt-get`, besides `flock`, `setpriv` and `timeout`, which every Ubuntu has. Also needed are read and write access to `/dev/kvm`, an x86_64 Ubuntu computer, 2 GB of free memory and about 3 GB of disk space.

## What is covered

- The simulated tests, both as an ordinary user and as root.
- `test_filesystems.py`: real ext4, XFS, btrfs and ZFS. Exact number of deletions, SHA-256 of a file that must stay, snapshots, btrfs subvolumes, ZFS datasets and nested mounts. Skipped everywhere except in the virtual machine.
- ShellCheck on the scripts in this folder.

## Limits

- The disks are small, virtual and single. RAID and very large folders are not tested.
- Sudden power loss is not tested; `kill -9` is.
- `noble` starts about two minutes slower, because it waits for the network that is not there.

## Use in another project

Copy `vm.sh`, `guest.sh` and this README to `tests/vm/`, and `tests/test_vm_script.py` to `tests/`, add `.work/` to `.gitignore`, set `VM_PACKAGES` in `vm.sh`, and change `prepare` and the list of tests at the end of `guest.sh`.
