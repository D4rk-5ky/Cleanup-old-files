#!/usr/bin/env bash
# Runs INSIDE the virtual machine, as root, started by vm.sh.
# It formats the VM's two extra disks, so it refuses to run anywhere else.
set -euo pipefail

refuse() { printf 'guest: refusing to run: %s\n' "$*" >&2; exit 1; }

[[ "${SANDBOX_GUEST:-}" == yes ]] || refuse "not started by vm.sh"
[[ "$(id -u)" == 0 ]] || refuse "not root in the VM"
[[ "$(systemd-detect-virt)" == kvm ]] || refuse "this is not a KVM virtual machine"
[[ "$(hostname)" == sandbox-vm ]] || refuse "this is not the sandbox VM"
for disk in sandbox1 sandbox2; do
    [[ -b "/dev/disk/by-id/virtio-$disk" ]] || refuse "sandbox disk $disk is missing"
done

cd /work/project
export DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1

# Everything that does not depend on the project's own files. Done once per VM: a VM that
# is kept for reuse already has it, and gets only new project files.
prepare() {
    printf '== Preparing the VM\n'
    dpkg --install /work/debs/*.deb >/tmp/install.log 2>&1 \
        || { cat /tmp/install.log; exit 1; }
    for locale in da_DK.UTF-8 da_DK.ISO-8859-1 ja_JP.EUC-JP; do
        localedef -i "${locale%%.*}" -f "${locale#*.}" "$locale" || (($? == 1))
    done
}
[[ -e /work/prepared ]] || prepare
if [[ "${SANDBOX_MODE:-run}" == prepare ]]; then
    cd /
    rm -rf /work/project /work/debs
    touch /work/prepared
    sync
    exit 0
fi
modprobe zfs

printf 'Kernel %s, %s\n' "$(uname -r)" "$(python3 --version)"
printf 'btrfs %s, %s\n' "$(btrfs --version | head -n 1)" "$(zfs version | tail -n 1)"
printf 'Network interfaces: %s\n' "$(find /sys/class/net -mindepth 1 -printf '%f ')"

status=0
run() {
    printf '\n== %s\n' "$1"
    shift
    "$@" || { status=1; printf 'FAILED\n'; }
}

run "ShellCheck" shellcheck tests/vm/vm.sh tests/vm/guest.sh
# The simulated tests write only in tests/.work, so its folder must be writable.
chown -R nobody:nogroup /work/project
run "Simulated tests as an ordinary user" \
    setpriv --reuid=nobody --regid=nogroup --clear-groups python3 -m unittest discover -s tests
run "Simulated tests as root" python3 -m unittest discover -s tests
run "Real filesystem tests" env CLEANUP_SANDBOX=yes python3 -m unittest discover -v -s tests/vm
exit "$status"
