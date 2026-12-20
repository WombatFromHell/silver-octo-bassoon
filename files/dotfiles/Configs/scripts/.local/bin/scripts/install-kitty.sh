#!/usr/bin/env bash
# Install or remove kitty desktop integration from ~/.local/kitty.app.
# Both directions are idempotent: re-running converges to the same state
# (install restores pristine desktop files before sed, so Icon/Exec
# substitutions never double-apply).
set -euo pipefail

# Resolved home so desktop entries get real absolute paths, not symlinked ones
app="$(readlink -f ~)/.local/kitty.app"

case "${1:-}" in
  install)
    [[ -d $app ]] || { echo "kitty not found in $app -- install it first" >&2; exit 1; }
    mkdir -p ~/.local/bin ~/.local/share/applications ~/.config
    # Symlink kitty and kitten into PATH (assuming ~/.local/bin is system-wide)
    ln -sf "$app"/bin/kitty "$app"/bin/kitten ~/.local/bin/
    # Desktop files, then point Icon/Exec at absolute paths
    cp "$app"/share/applications/{kitty,kitty-open}.desktop ~/.local/share/applications/
    sed -i "s|Icon=kitty|Icon=$app/share/icons/hicolor/256x256/apps/kitty.png|g" ~/.local/share/applications/kitty*.desktop
    sed -i "s|Exec=kitty|Exec=$app/bin/kitty|g" ~/.local/share/applications/kitty*.desktop
    # Make xdg-terminal-exec (and hence desktop environments that support it) use kitty
    echo 'kitty.desktop' >~/.config/xdg-terminals.list
    ;;
  uninstall)
    rm -f ~/.local/bin/kitty ~/.local/bin/kitten
    rm -f ~/.local/share/applications/kitty{,-open}.desktop
    # Drop only our line; never clobber other terminals the user listed
    [[ ! -f ~/.config/xdg-terminals.list ]] || sed -i '/^kitty\.desktop$/d' ~/.config/xdg-terminals.list
    ;;
  *)
    echo "usage: $(basename "$0") {install|uninstall}" >&2
    exit 1
    ;;
esac
