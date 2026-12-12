#!/usr/bin/env bash
# Validate the packaged Niri and Hyprland defaults with the compositors' own
# parsers, loaded through the user files that new accounts receive.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
share=$root/pkgs/arche-tui-stack/files/usr/share/arche
if ! command -v niri >/dev/null || ! command -v Hyprland >/dev/null; then
  pacman -S --needed --noconfirm niri hyprland >/dev/null
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
sed "s|/usr/share/arche|$share|" "$share/skel/.config/niri/config.kdl" > "$work/config.kdl"
sed "s|/usr/share/arche|$share|" "$share/skel/.config/hypr/hyprland.lua" > "$work/hyprland.lua"
niri validate -c "$work/config.kdl"
mkdir -m 700 "$work/runtime"
result=$(XDG_RUNTIME_DIR="$work/runtime" Hyprland --i-am-really-stupid --verify-config -c "$work/hyprland.lua" 2>&1) || true
grep -qx 'config ok' <<< "$result" || { printf '%s\n' "$result" >&2; exit 1; }
echo 'Niri and Hyprland default configurations validated'
