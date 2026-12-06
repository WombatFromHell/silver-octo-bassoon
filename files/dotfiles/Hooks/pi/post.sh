#!/usr/bin/env bash
# ~/.agents/skills mirrors the dotfiles skill tree with exactly one link per
# file. pi/pig's 'read' tool errors on files behind more than one symlink
# (~/.config/dotfiles -> ~/.ansible-root), so links point straight at the
# resolved dotfiles file. Idempotent: creates missing links, rewrites multi-hop
# ones, leaves files that are not links (e.g. handoff) alone.
set -euo pipefail

SRC="$HOME/.ansible-root/files/dotfiles/Configs/pi/.agents/skills"
DST="$HOME/.agents/skills"

if ! [ -d "$SRC" ]; then
  echo "$SRC doesn't exist, skipping skill link fix..."
  exit 0
fi

mkdir -p "$DST"

while IFS= read -r src; do
  dst="$DST/${src#"$SRC"/}"
  if [ -e "$dst" ] && ! [ -L "$dst" ]; then
    continue
  fi
  mkdir -p "$(dirname "$dst")"
  ln -sfn "$(realpath "$src")" "$dst"
done < <(find "$SRC" -type f)
