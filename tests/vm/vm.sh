#!/usr/bin/env bash
# Runs this project's tests in a KVM virtual machine. Optional, and separate from
# the simulated tests in tests/. Everything it creates is in .work/vm/.
# See README.md in this folder.
set -euo pipefail

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PROJECT=$(cd -- "$HERE/../.." && pwd -P)
STATE="$PROJECT/.work/vm"
MARKER="$STATE/created-by-vm.sh"

# Packages installed inside the VM only.
VM_PACKAGES=(zfsutils-linux shellcheck)
VM_MEMORY_MB=2048
VM_CPUS=2
VM_TIMEOUT_SECONDS=1800
ARCHIVE_KEYS=/usr/share/keyrings/ubuntu-archive-keyring.gpg
IMAGE_KEYS=/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg

# The chat that is asking. Claude Code sets its session ID; anything else can set VM_CHAT.
CHAT=${VM_CHAT:-${CLAUDE_CODE_SESSION_ID:-}}
KVM=/dev/kvm

# The virtual machine that is running now: its folder and the process that holds it.
RUN=''
VM_PID=''

usage() {
    cat <<'TEXT'
Usage: tests/vm/vm.sh COMMAND

  run [--reuse] [RELEASE]
                 Run all tests in a KVM virtual machine without a network card.
  delete         Delete the virtual machines that this chat kept.
  clean          Delete .work/vm (images, packages, results). Refuses while a virtual
                 machine is running, or when another chat keeps one there.
  help           Show this help.

RELEASE is an Ubuntu name: resolute (default) or noble.
Without --reuse the virtual machine is new and is deleted afterwards. With --reuse this
chat keeps a prepared one, and each run starts from a clean copy of it.

The simulated tests do not need this: python3 -m unittest discover -s tests
TEXT
}

fail() { printf 'vm: %s\n' "$*" >&2; exit 1; }

need() {
    local tool
    for tool in "$@"; do
        command -v "$tool" >/dev/null || fail "'$tool' is not installed. Nothing was run."
    done
}

make_state() {
    if [[ -e "$STATE" && ! -f "$MARKER" ]]; then
        fail "$STATE exists but was not created by this script. Nothing was changed."
    fi
    # Programs started here put their temporary files in the project as well.
    export TMPDIR="$STATE/tmp"
    mkdir -p "$TMPDIR"
    lock_state --shared || fail "'vm.sh clean' is deleting .work/vm. Try again."
}

# Lock .work/vm: shared by every run, exclusive for clean. The programs started here
# inherit the lock, so it lasts as long as a virtual machine, even if this script is killed.
lock_state() {
    local fd
    exec {fd}>>"$MARKER"
    flock "$1" --nonblock "$fd" && [[ "$MARKER" -ef "/proc/self/fd/$fd" ]]
}

# Each virtual machine has its own folder, with an 'owner' file that names the chat that
# made it. The file is locked while the folder is in use.
list_vms() {
    local vm
    for vm in "$STATE"/run.* "$STATE"/kept/*; do
        [[ ! -d "$vm" ]] || printf '%s\0' "$vm"
    done
}

is_ours() { [[ -f "$1/owner" ]] && grep -qxF -- "chat=$CHAT" "$1/owner"; }

# Delete one virtual machine of this chat. Fails if a run is using it.
remove_vm() {
    local fd status=0
    is_ours "$1" || return 1
    exec {fd}<"$1/owner"
    if flock --exclusive --nonblock "$fd"; then rm -rf -- "$1"; else status=1; fi
    exec {fd}<&-
    return "$status"
}

new_run() {
    local fd
    RUN=$(mktemp -d "$STATE/run.XXXXXX")
    exec {fd}>>"$RUN/owner"
    flock --shared "$fd"
    printf 'chat=%s\n' "$CHAT" >>"$RUN/owner"
}

# Stop this script's own virtual machine, if it still runs, and delete its folder.
# VM_PID is a child that was not waited for yet, so the number cannot be someone else's.
end_run() {
    if [[ -n "$VM_PID" ]]; then
        kill "$VM_PID" 2>/dev/null || true
        wait "$VM_PID" 2>/dev/null || true
        VM_PID=''
    fi
    [[ -z "$RUN" ]] || rm -rf -- "$RUN"
    RUN=''
}

# Download the VM image and check Ubuntu's signature and checksum.
fetch_image() {
    local release=$1 cache=$2 name url
    name="$release-server-cloudimg-amd64"
    url="https://cloud-images.ubuntu.com/$release/current"
    [[ -f "$cache/image.ok" ]] && return
    printf 'Downloading the Ubuntu %s image (once, up to about 1 GB)...\n' "$release"
    local file
    for file in SHA256SUMS SHA256SUMS.gpg "$name.manifest" "$name.img"; do
        curl --fail --silent --show-error --location --output "$cache/$file" "$url/$file"
    done
    gpgv --quiet --keyring "$IMAGE_KEYS" "$cache/SHA256SUMS.gpg" "$cache/SHA256SUMS" 2>/dev/null \
        || fail "The image checksum list has no valid Ubuntu signature."
    (cd "$cache" && grep -E " \*?$name\.(img|manifest)\$" SHA256SUMS | sha256sum --check --strict --quiet) \
        || fail "The image checksum does not match."
    mv "$cache/$name.img" "$cache/image.qcow2"
    mv "$cache/$name.manifest" "$cache/manifest"
    : >"$cache/image.ok"
}

# Download signed packages with a private apt folder; the system's apt is not used.
fetch_packages() {
    local release=$1 cache=$2 apt="$2/apt"
    [[ -f "$cache/packages.ok" ]] && return
    printf 'Downloading packages for the VM (once)...\n'
    mkdir -p "$apt/etc/preferences.d" "$apt/etc/apt.conf.d" "$apt/state/lists/partial" \
        "$apt/cache/archives/partial" "$cache/debs"
    : >"$apt/status"
    local suite
    for suite in "$release" "$release-updates" "$release-security"; do
        printf 'deb [arch=amd64 signed-by=%s] http://archive.ubuntu.com/ubuntu %s main universe\n' \
            "$ARCHIVE_KEYS" "$suite"
    done >"$apt/sources.list"
    cat >"$apt/apt.conf" <<EOF
Dir::Etc "$apt/etc";
Dir::Etc::sourcelist "$apt/sources.list";
Dir::Etc::sourceparts "-";
Dir::State "$apt/state";
Dir::State::status "$apt/status";
Dir::Cache "$apt/cache";
APT::Architecture "amd64";
APT::Architectures { "amd64"; };
EOF
    export APT_CONFIG="$apt/apt.conf"
    apt-get -qq update
    # Everything the packages need, except what the image already contains.
    local needed
    needed=$(apt-cache depends --recurse --no-recommends --no-suggests --no-conflicts \
        --no-breaks --no-replaces --no-enhances "${VM_PACKAGES[@]}" \
        | grep -E '^[a-z0-9]' | cut -d: -f1 | sort -u \
        | grep -vxF -f <(cut -f1 "$cache/manifest" | cut -d: -f1))
    (cd "$cache/debs" && xargs apt-get -qq download <<<"$needed")
    unset APT_CONFIG
    : >"$cache/packages.ok"
}

# Start a virtual machine in the folder $RUN and wait until it has turned itself off.
# With a fourth argument it starts from a copy of that kept virtual machine.
boot() {
    local mode=$1 release=$2 cache=$3 kept=${4:-} base=/cache/image.qcow2 mounts=()
    if [[ -n "$kept" ]]; then
        base=/kept/system.qcow2
        mounts=(--ro-bind "$kept" /kept)
    fi
    # Only changes are written here; the disk it starts from is never changed.
    qemu-img create -q -f qcow2 -b "$base" -F qcow2 -u "$RUN/system.qcow2" 12G
    local disk disks=()
    for disk in sandbox1 sandbox2; do
        qemu-img create -q -f qcow2 "$RUN/$disk.qcow2" 3G
        disks+=(-drive "file=/run-vm/$disk.qcow2,if=none,id=$disk,format=qcow2"
            -device "virtio-blk-pci,drive=$disk,serial=$disk")
    done
    tar -cf "$RUN/payload.tar" --owner=0 --group=0 \
        --exclude=.work --exclude=./.git --exclude=__pycache__ \
        --transform 's,^\.,project,' -C "$PROJECT" .
    [[ -n "$kept" ]] || tar -rf "$RUN/payload.tar" --owner=0 --group=0 -C "$cache" debs
    # A new ID makes a kept system run the commands below again.
    printf 'instance-id: sandbox-%s\nlocal-hostname: sandbox-vm\n' "${RUN##*.}" >"$RUN/meta-data"
    printf 'config: disabled\n' >"$RUN/network-config"
    cat >"$RUN/user-data" <<EOF
#cloud-config
runcmd:
  - mkdir -p /work
  - tar -xf /dev/disk/by-id/virtio-payload -C /work
  - "SANDBOX_GUEST=yes SANDBOX_MODE=$mode bash /work/project/tests/vm/guest.sh >/dev/virtio-ports/results 2>&1; echo SANDBOX-EXIT:\$? >/dev/virtio-ports/results"
  - poweroff
EOF
    cloud-localds --network-config="$RUN/network-config" "$RUN/seed.img" "$RUN/user-data" "$RUN/meta-data"

    # There is no network by design, so do not wait two minutes for one.
    # Needs systemd 256 or newer in the VM; older releases just start slower.
    local no_wait
    no_wait=$(printf '[Service]\nExecStart=\nExecStart=/usr/bin/true\n' | base64 -w0)

    printf 'Starting the VM (Ubuntu %s, no network card)...\n' "$release"
    : >"$RUN/results.log"
    local status=0
    # In the background, so that Ctrl+C or a stop request ends it at once. If this script
    # is killed, --pdeathsig stops the virtual machine too.
    setpriv --pdeathsig TERM timeout --kill-after=10 "$VM_TIMEOUT_SECONDS" \
        bwrap --unshare-all --die-with-parent --clearenv --setenv PATH /usr/bin \
        --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
        --proc /proc --dev /dev --dev-bind "$KVM" /dev/kvm --tmpfs /tmp --tmpfs /var/tmp \
        --ro-bind "$cache" /cache --bind "$RUN" /run-vm "${mounts[@]}" -- \
        qemu-system-x86_64 -nodefaults -no-user-config -no-reboot -display none \
        -machine q35,accel=kvm -cpu host -smp "$VM_CPUS" -m "$VM_MEMORY_MB" \
        -nic none -sandbox on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny \
        -smbios "type=11,value=io.systemd.credential.binary:systemd.unit-dropin.systemd-networkd-wait-online.service=$no_wait" \
        -device virtio-rng-pci \
        -drive file=/run-vm/system.qcow2,if=none,id=system,format=qcow2 \
        -device virtio-blk-pci,drive=system,bootindex=0 \
        -drive file=/run-vm/seed.img,if=virtio,format=raw,readonly=on \
        -drive file=/run-vm/payload.tar,if=none,id=payload,format=raw,readonly=on \
        -device virtio-blk-pci,drive=payload,serial=payload \
        "${disks[@]}" \
        -serial file:/run-vm/console.log \
        -device virtio-serial-pci -chardev file,id=results,path=/run-vm/results.log \
        -device virtserialport,chardev=results,name=results &
    VM_PID=$!
    printf 'pid=%s\n' "$VM_PID" >>"$RUN/owner"
    wait "$VM_PID" || status=$?
    VM_PID=''

    tr -d '\r' <"$RUN/results.log" >"$RUN/result"
    cp "$RUN/console.log" "$STATE/results/$release-console.log" 2>/dev/null || true
    cp "$RUN/result" "$STATE/results/$release.log"
    cat "$RUN/result"
    ((status == 0)) || fail "The VM did not finish normally (status $status). See .work/vm/results/."
    grep -qx 'SANDBOX-EXIT:0' "$RUN/result" || fail "Tests in the VM FAILED."
}

# Find this chat's prepared virtual machine, or make it. Sets KEPT.
# It is a turned-off disk with all packages installed and without project files.
prepare_kept() {
    local release=$1 cache=$2 signature fd
    [[ -n "$CHAT" ]] \
        || fail "--reuse needs to know which chat this is. Set VM_CHAT to a unique name for it."
    KEPT="$STATE/kept/$release-$(printf '%s' "$CHAT" | sha256sum | cut -c1-16)"
    # Made again when the packages, the image or guest.sh changed.
    signature=$({
        cat "$HERE/guest.sh"
        cd "$cache" && find image.qcow2 debs -printf '%p %s %T@\n' | sort
    } | sha256sum | cut -d' ' -f1)
    if [[ -e "$KEPT" ]]; then
        is_ours "$KEPT" || fail "$KEPT has no record that it belongs to this chat. Nothing was changed."
        exec {fd}<"$KEPT/owner"
        flock --shared --nonblock "$fd" && [[ "$KEPT/owner" -ef "/proc/self/fd/$fd" ]] \
            || fail "This chat's kept VM is being deleted. Try again."
        if grep -qxF -- "signature=$signature" "$KEPT/owner"; then
            printf "Using this chat's prepared VM.\n"
            return
        fi
        exec {fd}<&-
        remove_vm "$KEPT" || fail "This chat's kept VM is outdated, but another run is using it. Try again later."
    fi
    printf 'Preparing a VM that this chat can use again...\n'
    new_run
    boot prepare "$release" "$cache"
    printf 'signature=%s\n' "$signature" >>"$RUN/owner"
    find "$RUN" -mindepth 1 ! -name owner ! -name system.qcow2 -delete
    chmod a-w "$RUN/system.qcow2"
    mkdir -p "$STATE/kept"
    # Fails if another run of this chat was faster. The lock moves along with the folder.
    mv -T -- "$RUN" "$KEPT" || fail "Another run of this chat prepared the same VM. Try again."
    RUN=''
}

run_vm() {
    local reuse=no
    if [[ "${1:-}" == --reuse ]]; then
        reuse=yes
        shift
    fi
    local release=${1:-resolute}
    [[ "$release" =~ ^[a-z]+$ ]] || fail "Invalid release name."
    [[ "$(uname -m)" == x86_64 ]] || fail "The VM test supports x86_64 only."
    need qemu-system-x86_64 qemu-img cloud-localds bwrap curl gpgv apt-get tar timeout flock setpriv
    [[ -r "$KVM" && -w "$KVM" ]] || fail "No access to $KVM. Nothing was run."
    make_state
    local cache="$STATE/cache/$release" KEPT=''
    mkdir -p "$cache" "$STATE/results"
    fetch_image "$release" "$cache"
    fetch_packages "$release" "$cache"
    [[ "$reuse" == no ]] || prepare_kept "$release" "$cache"

    # Everything the VM writes goes to this folder, which is deleted afterwards.
    new_run
    boot run "$release" "$cache" "$KEPT"
    end_run
    if [[ "$reuse" == yes ]]; then
        printf "All tests in the VM passed. This chat's prepared VM is kept; 'vm.sh delete' removes it.\n"
    else
        printf 'All tests in the VM passed. The VM has been deleted.\n'
    fi
}

delete_kept() {
    [[ -f "$MARKER" ]] || { printf 'Nothing to delete.\n'; return; }
    local vm status=0
    while IFS= read -r -d '' vm; do
        is_ours "$vm" || continue
        if remove_vm "$vm"; then
            printf 'Deleted %s\n' "$vm"
        else
            printf 'vm: %s is in use and was not deleted.\n' "$vm" >&2
            status=1
        fi
    done < <(list_vms)
    ((status == 0)) || exit 1
    printf 'This chat keeps no virtual machine here now.\n'
}

clean() {
    [[ -e "$STATE" ]] || { printf 'Nothing to clean.\n'; return; }
    [[ -f "$MARKER" && ! -L "$STATE" ]] || fail "$STATE was not created by this script. Nothing was deleted."
    lock_state --exclusive || fail "A test VM from .work/vm is still running or being prepared. Nothing was deleted."
    local vm others=()
    while IFS= read -r -d '' vm; do
        is_ours "$vm" || others+=("$vm")
    done < <(list_vms)
    if ((${#others[@]})); then
        printf 'vm: Not made by this chat: %s\n' "${others[@]}" >&2
        fail "Nothing was deleted. If those chats are finished, you can delete these folders yourself."
    fi
    rm -rf -- "$STATE"
    printf 'Deleted %s\n' "$STATE"
}

# Once this script is ending, a second Ctrl+C must not interrupt the clean-up.
trap "trap '' INT TERM HUP; end_run" EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

[[ "$CHAT" =~ ^[A-Za-z0-9._-]*$ ]] || fail "The chat name may contain only letters, digits, dots, - and _."

command=${1:-help}
(($# == 0)) || shift
case "$command" in
    run) run_vm "$@" ;;
    delete) delete_kept ;;
    clean) clean ;;
    help | -h | --help) usage ;;
    *) usage >&2; exit 2 ;;
esac
