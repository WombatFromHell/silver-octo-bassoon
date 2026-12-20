#!/usr/bin/env bash
# Desktop shim for deepseek-harness: launches the desktop-app binary (the same
# `deepseek-harness %U` the packaged .desktop entry runs) under the helpers
# llm.fish uses for wdsh — LACT "LLM" profile, gamemode with VRR off, then "UV"
# restored. Self-contained so a .desktop launch needs neither fish nor
# config.fish (which only sources the helpers when interactive). Update
# helpers/llm.fish if this drifts. Not serve_dsh: that tailscale route is for
# the console server, not this app.
set -euo pipefail

export PATH="$HOME/.nix-profile/bin:$HOME/.local/bin:/usr/bin:/bin:$PATH"

# Same as _lact in llm.fish. Failures are reported, not fatal: a box without the
# LACT flatpak should still launch the app, as the fish version does.
lact() {
    flatpak run --command=lact io.github.ilya_zlobintsev.LACT cli "$@" ||
        echo "deepseek-harness: lact profile set $* failed" >&2
}

lact profile set LLM
rc=0
env ENABLE_VRR=0 gamemode -- deepseek-harness "$@" || rc=$?
lact profile set UV
exit "$rc"
