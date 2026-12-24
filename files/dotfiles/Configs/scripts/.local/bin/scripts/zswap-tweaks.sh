#!/usr/bin/env bash
# zswap-tweaks.sh: zswap + swap tuning for a big-resident-model workstation. Idempotent.
# Two tweaks:
#   1. vm.swappiness = 100 via a sysctl.d conf (live immediately).
#   2. zswap.enabled=1 zswap.compressor=zstd zswap.max_pool_percent=35 on the kernel cmdline
#      (live at next reboot): rpm-ostree kargs on Bazzite/ostree, else GRUB_CMDLINE_LINUX_DEFAULT.
set -euo pipefail

readonly KARGS=(zswap.enabled=1 zswap.compressor=zstd zswap.max_pool_percent=35)
# DESTDIR-style test hook (bats): prefix every managed path with this and skip the sudo re-exec.
readonly ROOT=${ZSWAP_TWEAKS_ROOT:-}
# Same path the old multi-knob script used, so a legacy conf gets replaced instead of lingering.
readonly SYSCTL_CONF=$ROOT/etc/sysctl.d/99-memory.conf

die() { echo "$*" >&2; exit 1; }

if ((EUID != 0)) && [[ -z $ROOT ]]; then exec sudo -- "$0" "$@"; fi

printf '%s\n' '# Managed by zswap-tweaks.sh' 'vm.swappiness = 100' >"$SYSCTL_CONF"
sysctl -p "$SYSCTL_CONF" >/dev/null
echo "updated   $SYSCTL_CONF (vm.swappiness = 100)"

if command -v rpm-ostree >/dev/null; then
  # Bazzite/ostree: boot entries (not /etc/default/grub) are the source of truth; rpm-ostree
  # kargs --append-if-missing is the documented, idempotent way to add them.
  for a in "${KARGS[@]}"; do rpm-ostree kargs --append-if-missing="$a"; done
elif command -v grub2-mkconfig >/dev/null && [[ -f $ROOT/etc/default/grub ]]; then
  conf=$ROOT/etc/default/grub
  grep -q '^GRUB_CMDLINE_LINUX_DEFAULT="' "$conf" || die "$conf: no quoted GRUB_CMDLINE_LINUX_DEFAULT line"
  defaults=$(sed -n 's/^GRUB_CMDLINE_LINUX_DEFAULT="\([^"]*\)".*/\1/p' "$conf")
  for a in "${KARGS[@]}"; do
    [[ " $defaults " == *" $a "* ]] || defaults+=" $a"
  done
  sed -i "s|^GRUB_CMDLINE_LINUX_DEFAULT=.*|GRUB_CMDLINE_LINUX_DEFAULT=\"$defaults\"|" "$conf"
  # On Fedora /boot/grub2/grub.cfg is the real file on BIOS and UEFI alike (the /etc/grub2*.cfg
  # and ESP paths are symlinks to it), and this also rebuilds the BLS entry options lines.
  grub2-mkconfig -o "$ROOT/boot/grub2/grub.cfg"
else
  die "neither rpm-ostree nor grub2-mkconfig found; set these kargs manually: ${KARGS[*]}"
fi
echo "kargs ensured: ${KARGS[*]} (takes effect at next reboot)"
