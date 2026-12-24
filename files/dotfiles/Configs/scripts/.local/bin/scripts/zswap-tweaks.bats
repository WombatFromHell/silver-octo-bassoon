#!/usr/bin/env bats
# Tests for zswap-tweaks.sh
#
# Fully mocked, runs as non-root: ZSWAP_TWEAKS_ROOT (DESTDIR-style hook) redirects the managed
# paths into a sandbox, and sysctl/rpm-ostree/grub2-mkconfig/sudo are PATH stubs. Idempotency
# means: run twice, the second run leaves every managed file byte-identical.
#
# Stub dirs are used WITHOUT inheriting $PATH where a host tool (the real rpm-ostree) would
# change the script's branch; each test gets exactly the tools it should see.
#
# Run with:  bats zswap-tweaks.bats

setup() {
  SCRIPT="$(dirname "$BATS_TEST_FILENAME")/zswap-tweaks.sh"
  mkdir -p /var/mnt/data0/temp/scripts
  SANDBOX="$(mktemp -d /var/mnt/data0/temp/scripts/zswap-bats.XXXXXX)"
  export ZSWAP_TWEAKS_ROOT=$SANDBOX
  mkdir -p "$SANDBOX/etc/sysctl.d" "$SANDBOX/etc/default" "$SANDBOX/all" "$SANDBOX/gbin"

  # sudo must never run in tests: fail loudly if the script tries to re-exec through it.
  for d in "$SANDBOX/all" "$SANDBOX/gbin"; do
    printf '#!/usr/bin/env bash\necho sudo >> %s/calls\nexit 99\n' "$SANDBOX" >"$d/sudo"
    printf '#!/usr/bin/env bash\necho "$*" >> %s/sysctl.calls\n' "$SANDBOX" >"$d/sysctl"
    chmod +x "$d/sudo" "$d/sysctl"
  done
  for d in "$SANDBOX/all" "$SANDBOX/gbin"; do
    printf '#!/usr/bin/env bash\necho "$*" >> %s/grubmkconfig.calls\n' "$SANDBOX" >"$d/grub2-mkconfig"
    chmod +x "$d/grub2-mkconfig"
  done
  # rpm-ostree stub: `kargs --append-if-missing=K=V` adds only if absent, like the real one.
  cat >"$SANDBOX/all/rpm-ostree" <<EOF
#!/usr/bin/env bash
store=$SANDBOX/kargs
if [[ \$1 == kargs && \$2 == --append-if-missing=* ]]; then
  a=\${2#*=}
  grep -qxF -- "\$a" "\$store" 2>/dev/null || echo "\$a" >> "\$store"
else
  echo "unexpected rpm-ostree args: \$*" >&2
  exit 2
fi
EOF
  chmod +x "$SANDBOX/all/rpm-ostree"
  # The grub branch needs real grep/sed but must not see the host's real rpm-ostree.
  ln -s "$(command -v bash)" "$SANDBOX/gbin/bash"
  ln -s "$(command -v grep)" "$SANDBOX/gbin/grep"
  ln -s "$(command -v sed)" "$SANDBOX/gbin/sed"
}

teardown() {
  rm -rf "$SANDBOX"
}

run_ostree() { run env PATH="$SANDBOX/all:$PATH" "$SCRIPT"; }
run_grub() { run env PATH="$SANDBOX/gbin" "$SCRIPT"; }

@test "swappiness conf is applied and byte-identical on a second run" {
  run_ostree
  [[ $status -eq 0 ]]
  conf=$SANDBOX/etc/sysctl.d/99-memory.conf
  grep -qxF 'vm.swappiness = 100' "$conf"
  before=$(sha256sum <"$conf")
  run_ostree
  [[ $status -eq 0 ]]
  [[ $(sha256sum <"$conf") == "$before" ]]
  [[ $(wc -l <"$SANDBOX/sysctl.calls") -eq 2 ]]
}

@test "rpm-ostree kargs: each of the three present exactly once after two runs" {
  run_ostree
  run_ostree
  [[ $status -eq 0 ]]
  store=$SANDBOX/kargs
  [[ $(wc -l <"$store") -eq 3 ]]
  for a in zswap.enabled=1 zswap.compressor=zstd zswap.max_pool_percent=35; do
    [[ $(grep -cxF -- "$a" "$store") -eq 1 ]]
  done
}

@test "grub: kargs appended once to GRUB_CMDLINE_LINUX_DEFAULT, stable across runs" {
  printf 'GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="quiet splash rhgb"\n' >"$SANDBOX/etc/default/grub"
  run_grub
  [[ $status -eq 0 ]]
  want='GRUB_CMDLINE_LINUX_DEFAULT="quiet splash rhgb zswap.enabled=1 zswap.compressor=zstd zswap.max_pool_percent=35"'
  [[ $(grep '^GRUB_CMDLINE_LINUX_DEFAULT=' "$SANDBOX/etc/default/grub") == "$want" ]]
  run_grub
  [[ $status -eq 0 ]]
  [[ $(grep '^GRUB_CMDLINE_LINUX_DEFAULT=' "$SANDBOX/etc/default/grub") == "$want" ]]
  [[ $(wc -l <"$SANDBOX/grubmkconfig.calls") -eq 2 ]]
  grep -qF -- "-o $SANDBOX/boot/grub2/grub.cfg" "$SANDBOX/grubmkconfig.calls"
}

@test "never re-execs through sudo" {
  run_ostree
  [[ $status -eq 0 ]]
  [[ ! -e $SANDBOX/calls ]]
}

@test "no rpm-ostree and no grub2-mkconfig: dies with a clear message" {
  # PATH with neither tool and no inherited dirs (the host has the real rpm-ostree).
  mkdir -p "$SANDBOX/empty"
  ln -s "$(command -v bash)" "$SANDBOX/empty/bash"
  cp "$SANDBOX/all/sysctl" "$SANDBOX/empty/sysctl"
  run env PATH="$SANDBOX/empty" "$SCRIPT"
  [[ $status -ne 0 ]]
  [[ $output == *'neither rpm-ostree nor grub2-mkconfig'* ]]
}