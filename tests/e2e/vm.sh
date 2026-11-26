#!/bin/bash
# End-to-end deploy test inside a disposable VM.
#
# Bare qemu, no root: /dev/kvm is 0666, and slirp's hostfwd puts the guest on the
# host loopback at :2222. Run it through the flake so the guest image is pinned:
#   nix run .#test           # Arch guest: boot, deploy twice, assert changed=0, tear down
#   nix run .#test-fedora    # Fedora Cloud Base guest, same flow
#   nix run .#vm-up          # boot and leave it up (ssh -p 2222 ansible@127.0.0.1)
#   nix run .#vm-up-fedora   # ditto for the Fedora guest
#
# The base image is a read-only store path; every run boots a qcow2 overlay backed
# by it, so the base stays pristine and a reset is just deleting the overlay.
#
# Usage: vm.sh [--boot-only] [playbook] [extra ansible-playbook args...]
#   default playbook: tests/test_idempotency.yml (two passes, asserts changed=0)
# The guest target comes from E2E_GUEST (set by the flake app, default: arch).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$ROOT"

IMAGE="${E2E_IMAGE:?guest image not set - run it as: nix run .#test}"
GUEST="${E2E_GUEST:-arch}"
WORK="${E2E_WORK:-/var/mnt/data0/temp/$(basename "$ROOT")/e2e-${GUEST}}"
OVERLAY="$WORK/overlay.qcow2"
SEED="$WORK/seed.iso"
KEY="$WORK/e2e_key"
PIDFILE="$WORK/qemu.pid"
HOST="e2e-${GUEST}"
HOST_IP=127.0.0.1
HOST_USER="${E2E_USER:-ansible}"

BOOT_ONLY=0
if [[ "${1:-}" == "--boot-only" ]]; then BOOT_ONLY=1; shift; fi

guest() {
  ssh -p 2222 -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o ConnectTimeout=5 "$HOST_USER@$HOST_IP" "$@"
}

fail() { echo "E2E FAIL: $*" >&2; exit 1; }

# vm.sh takes no flag except --boot-only; a stray one would become PB and fail only
# after the guest has already booted.
if [[ "${1:-}" == -* ]]; then
  fail "unsupported argument: ${1} (usage: vm.sh [--boot-only] [playbook] [ansible args...])"
fi

cleanup() {
  [[ -f "$PIDFILE" ]] && kill "$(cat "$PIDFILE")" >/dev/null 2>&1 || true
  rm -f "$OVERLAY" "$SEED" "$PIDFILE" "$WORK/user-data.yaml"
}

mkdir -p "$WORK"
export E2E_WORK="$WORK"
cleanup # drop any VM left behind by an interrupted or --boot-only run
[[ -f "$KEY" ]] || ssh-keygen -t ed25519 -N '' -f "$KEY" >/dev/null

# --boot-only leaves the domain running, so there is nothing to tear down on exit.
[[ "$BOOT_ONLY" == 1 ]] || trap cleanup EXIT

# The 2 GiB cloud image is too small for a full `pacman -Syu` (Arch keeps its download
# cache) plus the 346 MB fonts fixture, so grow the overlay — the read-only backing
# store is untouched, and cloud-init's resize_rootfs grows the root FS to match.
qemu-img create -f qcow2 -b "$IMAGE" -F qcow2 "$OVERLAY" >/dev/null
qemu-img resize "$OVERLAY" 8G >/dev/null
# The pubkey must sit inside the user entry: top-level ssh_authorized_keys only authorizes
# the image's default user, not the `ansible` user we connect as.
USERDATA="$WORK/user-data.yaml"
sed "s|@SSH_KEY@|$(cat "$KEY.pub")|" "$SCRIPT_DIR/cloud-init/user-data.yaml" > "$USERDATA"
cloud-localds "$SEED" "$USERDATA" "$SCRIPT_DIR/cloud-init/meta-data.yaml" >/dev/null

echo "Booting qemu guest on :2222"
qemu-system-x86_64 -accel kvm -cpu host -m 2048 -smp 2 -display none \
  -serial file:"$WORK/console.log" \
  -drive file="$OVERLAY",if=virtio \
  -drive file="$SEED",format=raw,if=virtio \
  -nic user,hostfwd=tcp:127.0.0.1:2222-:22 \
  -pidfile "$PIDFILE" -daemonize

ready=0
for _ in {1..60}; do
  if guest true; then ready=1; break; fi
  sleep 2
done
[[ $ready -eq 1 ]] || fail "guest sshd never came up on :2222 (see $WORK/console.log)"

# cloud-init installs packages asynchronously, and Ansible's interpreter on the Fedora
# guest is one of them, so wait for the interpreter itself rather than sshd alone.
if [[ "$GUEST" == fedora ]]; then
  for _ in {1..60}; do
    guest 'test -x /usr/bin/python3.14' && break
    sleep 2
  done
  guest 'test -x /usr/bin/python3.14' || fail "cloud-init never installed python3.14 (see $WORK/console.log)"
fi

# Arch has no SELinux, so getenforce is not a precondition here.
guest 'python3 --version && sudo -n true' ||
  fail "guest needs python3 and passwordless sudo"

if [[ "$BOOT_ONLY" == 1 ]]; then
  echo "E2E VM up: ssh -p 2222 -i $KEY ansible@127.0.0.1"
  exit 0
fi

export ANSIBLE_LOCAL_TEMP="$WORK/tmp" ANSIBLE_BECOME_ASK_PASS=False
PB="${1:-tests/test_idempotency.yml}"
LOG="$WORK/run.log"
LOG2="$WORK/run2.log"

deploy() {
  local log="$1"
  shift
  ansible-playbook "$PB" -i inventory/e2e.yml \
    -e "target_hosts=$HOST" -e target_connection=ssh "$@" 2>&1 | tee "$log"
}

recap_of() { grep "^$HOST .*changed=" "$1" | tail -1; }

deploy "$LOG" "${@:2}"
recap="$(recap_of "$LOG")" || fail "no PLAY RECAP for $HOST"
failed="$(grep -o 'failed=[0-9]*' <<<"$recap" | head -1 | cut -d= -f2)"
[[ "$failed" == 0 ]] || fail "deploy failed: $recap"

# Idempotency is a *second invocation*: Ansible aggregates stats per run, so two
# passes inside one playbook can never report changed=0.
if [[ "$PB" == *idempotency* ]]; then
  deploy "$LOG2" "${@:2}"
  recap="$(recap_of "$LOG2")" || fail "no PLAY RECAP on second pass"
  changed="$(grep -o 'changed=[0-9]*' <<<"$recap" | head -1 | cut -d= -f2)"
  [[ "$changed" == 0 ]] || fail "second pass changed $changed tasks: $recap"
fi
echo "E2E OK: $recap"
