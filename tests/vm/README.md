# Virtual machine tests

An optional second check on real filesystems. The simulated tests in `tests/` do not need it, and it can be run on its own.

| Command | What it does |
|---|---|
| `tests/vm/vm.sh run` | All tests in a new Ubuntu 26.04 (`resolute`) virtual machine |
| `tests/vm/vm.sh run noble` | The same with Ubuntu 24.04 |
| `tests/vm/vm.sh clean` | Deletes `.work/vm/` |

It does not need root and installs nothing on your computer. If a required program is missing, it says so and stops.

## Isolation

- The virtual machine has no network card.
- It gets a copy of the project and cannot write to the original.
- Its disks are image files. It is deleted after every run, also after Ctrl+C.
- The QEMU process can see only the virtual machine's own files, the system's programs (read-only) and `/dev/kvm`. This uses `bwrap`, a small program that limits what another program can reach. No Docker, Incus or other container service is used.
- Creating and destroying ZFS pools, btrfs filesystems, snapshots and mounts happens only on the virtual machine's two extra disks. `guest.sh` refuses to run anywhere else.

If a project needs Docker or Incus for its tests, install and run them in `guest.sh`, inside the virtual machine.

## What is created

Everything is in `.work/vm/` in the project folder, which Git ignores and release archives must leave out:

- `cache/`: the Ubuntu image and packages, about 1 GB per release.
- `results/`: the output of the last run per release.
- `tmp/` and `run.*/`: temporary files and the virtual machine's disks.

The only network use is the download on the first run, from `cloud-images.ubuntu.com` and `archive.ubuntu.com`. Ubuntu's signatures and checksums are verified. The packages are installed only inside the virtual machine.

## Requirements

These programs must already be installed: `qemu-system-x86_64`, `qemu-img`, `cloud-localds`, `bwrap`, `curl`, `gpgv` and `apt-get`. Also needed are read and write access to `/dev/kvm`, an x86_64 Ubuntu computer, 2 GB of free memory and about 3 GB of disk space.

## What is covered

- The simulated tests, both as an ordinary user and as root.
- `test_filesystems.py`: real ext4, XFS, btrfs and ZFS. Exact number of deletions, SHA-256 of a file that must stay, snapshots, btrfs subvolumes, ZFS datasets and nested mounts. Skipped everywhere except in the virtual machine.
- ShellCheck on the scripts in this folder.

## Limits

- The disks are small, virtual and single. RAID and very large folders are not tested.
- Sudden power loss is not tested; `kill -9` is.
- `noble` starts about two minutes slower, because it waits for the network that is not there.

## Use in another project

Copy `vm.sh`, `guest.sh` and this README to `tests/vm/`, add `.work/` to `.gitignore`, set `VM_PACKAGES` in `vm.sh`, and change the list of tests at the end of `guest.sh`.
