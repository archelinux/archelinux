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
# Hyprland 0.57 sometimes crashes after parsing in a headless container; retry a
# crash (exit status above 128), but fail at once on a configuration error.
for attempt in 1 2 3; do
  status=0
  result=$(XDG_RUNTIME_DIR="$work/runtime" Hyprland --i-am-really-stupid --verify-config -c "$work/hyprland.lua" 2>&1) || status=$?
  if grep -qx 'config ok' <<< "$result"; then break; fi
  if (( status <= 128 || attempt == 3 )); then printf '%s\n' "$result" >&2; exit 1; fi
done
echo 'Niri and Hyprland default configurations validated'
