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

usage() {
    cat <<'TEXT'
Usage: tests/vm/vm.sh COMMAND

  run [RELEASE]  Run all tests in a new KVM virtual machine without a network card.
                 RELEASE is an Ubuntu name: resolute (default) or noble.
  clean          Delete .work/vm (images, packages, results).
  help           Show this help.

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
    : >"$MARKER"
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

run_vm() {
    local release=${1:-resolute}
    [[ "$release" =~ ^[a-z]+$ ]] || fail "Invalid release name."
    [[ "$(uname -m)" == x86_64 ]] || fail "The VM test supports x86_64 only."
    need qemu-system-x86_64 qemu-img cloud-localds bwrap curl gpgv apt-get tar timeout
    [[ -r /dev/kvm && -w /dev/kvm ]] || fail "No access to /dev/kvm. Nothing was run."
    make_state
    local cache="$STATE/cache/$release" run
    mkdir -p "$cache" "$STATE/results"
    fetch_image "$release" "$cache"
    fetch_packages "$release" "$cache"

    # Everything the VM writes goes to this folder, which is deleted afterwards.
    run=$(mktemp -d "$STATE/run.XXXXXX")
    # shellcheck disable=SC2064  # expand now: $run is local
    trap "rm -rf -- '$run'" EXIT

    qemu-img create -q -f qcow2 -b /cache/image.qcow2 -F qcow2 -u "$run/system.qcow2" 12G
    local disk disks=()
    for disk in sandbox1 sandbox2; do
        qemu-img create -q -f qcow2 "$run/$disk.qcow2" 3G
        disks+=(-drive "file=/run-vm/$disk.qcow2,if=none,id=$disk,format=qcow2"
            -device "virtio-blk-pci,drive=$disk,serial=$disk")
    done
    tar -cf "$run/payload.tar" --owner=0 --group=0 \
        --exclude=.work --exclude=./.git --exclude=__pycache__ \
        --transform 's,^\.,project,' -C "$PROJECT" .
    tar -rf "$run/payload.tar" --owner=0 --group=0 -C "$cache" debs
    printf 'instance-id: sandbox\nlocal-hostname: sandbox-vm\n' >"$run/meta-data"
    printf 'config: disabled\n' >"$run/network-config"
    cat >"$run/user-data" <<'EOF'
#cloud-config
runcmd:
  - mkdir /work
  - tar -xf /dev/disk/by-id/virtio-payload -C /work
  - "SANDBOX_GUEST=yes bash /work/project/tests/vm/guest.sh >/dev/virtio-ports/results 2>&1; echo SANDBOX-EXIT:$? >/dev/virtio-ports/results"
  - poweroff
EOF
    cloud-localds --network-config="$run/network-config" "$run/seed.img" "$run/user-data" "$run/meta-data"

    # There is no network by design, so do not wait two minutes for one.
    # Needs systemd 256 or newer in the VM; older releases just start slower.
    local no_wait
    no_wait=$(printf '[Service]\nExecStart=\nExecStart=/usr/bin/true\n' | base64 -w0)

    printf 'Starting the VM (Ubuntu %s, no network card)...\n' "$release"
    : >"$run/results.log"
    local status=0
    timeout --kill-after=10 "$VM_TIMEOUT_SECONDS" \
        bwrap --unshare-all --die-with-parent --clearenv --setenv PATH /usr/bin \
        --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
        --proc /proc --dev /dev --dev-bind /dev/kvm /dev/kvm --tmpfs /tmp --tmpfs /var/tmp \
        --ro-bind "$cache" /cache --bind "$run" /run-vm -- \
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
        -device virtserialport,chardev=results,name=results || status=$?

    tr -d '\r' <"$run/results.log" >"$STATE/results/$release.log"
    cp "$run/console.log" "$STATE/results/$release-console.log" 2>/dev/null || true
    cat "$STATE/results/$release.log"
    ((status == 0)) || fail "The VM did not finish normally (status $status). See .work/vm/results/."
    grep -qx 'SANDBOX-EXIT:0' "$STATE/results/$release.log" || fail "Tests in the VM FAILED."
    printf 'All tests in the VM passed. The VM has been deleted.\n'
}

clean() {
    [[ -e "$STATE" ]] || { printf 'Nothing to clean.\n'; return; }
    [[ -f "$MARKER" && ! -L "$STATE" ]] || fail "$STATE was not created by this script. Nothing was deleted."
    rm -rf -- "$STATE"
    printf 'Deleted %s\n' "$STATE"
}

command=${1:-help}
(($# == 0)) || shift
case "$command" in
    run) run_vm "$@" ;;
    clean) clean ;;
    help | -h | --help) usage ;;
    *) usage >&2; exit 2 ;;
esac
