#!/usr/bin/env bash
# Build a minimal installed system with the tunnel configured, for tunnel-leak.py.
# Run as root on Arch Linux or in a privileged Arch container. No loop devices:
# the file systems are written straight into the disk image.
#   tunnel-image.sh REPO_DIR OUT_DIR [SERVER_PORT]
# REPO_DIR holds the built xray and arche-tunnel packages. OUT_DIR receives
# disk.raw and server.json (the matching test server's keys, mode 0600).
set -euo pipefail
repo=$(realpath "${1:?repository directory with the xray and arche-tunnel packages}")
out=$(realpath -m "${2:?output directory}")
port=${3:-24443}
root=$(cd "$(dirname "$0")/../.." && pwd)
if (( EUID != 0 )); then
  echo 'Run as root.' >&2
  exit 1
fi
if [[ -e $out/disk.raw ]]; then
  echo "Refusing to overwrite $out/disk.raw" >&2
  exit 1
fi
mkdir -p "$out"
tree=$(mktemp -d /var/tmp/tunnel-image.XXXXXX)
esp=$(mktemp -d /var/tmp/tunnel-esp.XXXXXX)
trap 'umount -R "$tree" 2>/dev/null || true; rm -rf "$tree" "$esp"' EXIT

pacstrap -c "$tree" base linux-lts iwd curl python nftables iproute2 iw hostapd dnsmasq docker podman
pacstrap -c -U "$tree" "$repo"/xray-[0-9]*.pkg.tar.zst "$repo"/arche-tunnel-[0-9]*.pkg.tar.zst
# Arch container images skip etc/pacman.conf (NoExtract); the package removal test needs one.
[[ -e $tree/etc/pacman.conf ]] || install -m644 /etc/pacman.conf "$tree/etc/pacman.conf"

# The installed Arche network setup, so the tunnel's files have something to override.
echo leaktest-host > "$tree/etc/hostname"
ln -sf ../run/systemd/resolve/stub-resolv.conf "$tree/etc/resolv.conf"
install -Dm644 "$root/airootfs/etc/systemd/network/80-arche-wired.network" "$tree/etc/systemd/network/80-arche-wired.network"
systemctl --root="$tree" enable systemd-networkd.service systemd-resolved.service systemd-timesyncd.service iwd.service
# Test control channel over 9p; it never uses the network.
install -Dm755 "$root/tests/qemu/guest-control.sh" "$tree/usr/local/lib/arche-test/guest-control.sh"
cat > "$tree/etc/systemd/system/arche-test-control.service" <<'UNIT'
[Unit]
Description=Test control channel (test image only)
After=local-fs.target

[Service]
ExecStart=/usr/bin/bash /usr/local/lib/arche-test/guest-control.sh

[Install]
WantedBy=multi-user.target
UNIT
systemctl --root="$tree" enable arche-test-control.service
sed -i 's/^HOOKS=(\(.*\)autodetect /HOOKS=(\1/' "$tree/etc/mkinitcpio.conf"
arch-chroot "$tree" mkinitcpio -P

# Keys for the test server, and the share link the installer would have been given.
keys=$(arch-chroot "$tree" xray x25519)
private=$(sed -n 's/^PrivateKey: *//p' <<<"$keys")
public=$(sed -n 's/^Password[^:]*: *//p' <<<"$keys")
uuid=$(arch-chroot "$tree" xray uuid)
short_id=$(od -An -tx1 -N8 /dev/urandom | tr -d ' \n')
link="vless://$uuid@10.0.2.2:$port?type=tcp&security=reality&encryption=none&flow=xtls-rprx-vision&sni=www.example.com&fp=chrome&pbk=$public&sid=$short_id#leak%20test"
arch-chroot "$tree" arche-tunnel set --offline - <<<"$link"
(umask 077; python3 -c 'import json, sys; print(json.dumps(dict(zip(("uuid", "private_key", "short_id", "port", "link"), sys.argv[1:])), indent=2))' \
  "$uuid" "$private" "$short_id" "$port" "$link" > "$out/server.json")

# GPT disk: 512 MiB EFI system partition, then the root file system.
esp_uuid=$(cat /proc/sys/kernel/random/uuid)
root_uuid=$(cat /proc/sys/kernel/random/uuid)
printf 'PARTUUID=%s / ext4 rw,relatime 0 1\nPARTUUID=%s /boot vfat rw,fmask=0077,dmask=0077 0 2\n' "$root_uuid" "$esp_uuid" > "$tree/etc/fstab"
install -Dm644 "$tree/usr/lib/systemd/boot/efi/systemd-bootx64.efi" "$esp/EFI/BOOT/BOOTX64.EFI"
cp "$tree"/boot/vmlinuz-linux-lts "$tree"/boot/initramfs-linux-lts.img "$esp/"
printf 'timeout 0\ndefault arche.conf\n' | install -Dm644 /dev/stdin "$esp/loader/loader.conf"
printf 'title Arche tunnel test\nlinux /vmlinuz-linux-lts\ninitrd /initramfs-linux-lts.img\noptions root=PARTUUID=%s rw console=ttyS0,115200\n' "$root_uuid" \
  | install -Dm644 /dev/stdin "$esp/loader/entries/arche.conf"
root_mib=$(( $(du -sm "$tree" | cut -f1) * 13 / 10 + 512 ))
truncate -s $(( 1 + 512 + root_mib + 1 ))M "$out/disk.raw"
sfdisk --quiet "$out/disk.raw" <<EOF
label: gpt
start=1MiB, size=512MiB, type=U, uuid=$esp_uuid
start=513MiB, size=${root_mib}MiB, type=L, uuid=$root_uuid
EOF
mkfs.fat -F 32 --offset 2048 "$out/disk.raw" $(( 512 * 1024 ))
mcopy -s -i "$out/disk.raw@@1M" "$esp"/* ::
mkfs.ext4 -F -q -d "$tree" -E offset=$(( 513 * 1024 * 1024 )) "$out/disk.raw" "${root_mib}M"
echo "Built $out/disk.raw"
