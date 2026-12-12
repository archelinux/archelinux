#!/usr/bin/env bash
# Copy the packaged boot artwork into the ISO profile: GRUB theme for UEFI, splash for BIOS.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
package=${1:?usage: stage-boot-theme.sh arche-boot-theme-*.pkg.tar.zst}
[[ -f $package ]] || { echo "Missing boot theme package: $package" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
bsdtar -xf "$package" -C "$work" usr/share/grub/themes/arche usr/share/arche/boot/syslinux-splash.png
rm -rf "$root/grub/themes/arche"
mkdir -p "$root/grub/themes"
cp -R "$work/usr/share/grub/themes/arche" "$root/grub/themes/arche"
install -m644 "$work/usr/share/arche/boot/syslinux-splash.png" "$root/syslinux/splash.png"
