#!/usr/bin/env bash
set -euo pipefail
share=/run/arche-test
exec >"$share/install.log" 2>&1
trap 'echo "$?" > "$share/status"' EXIT
set -x
[[ $(systemd-detect-virt --vm) =~ ^(kvm|qemu)$ ]]
[[ $(lsblk -bndo SIZE /dev/vda) == 25769803776 ]]
[[ $(lsblk -nrpo NAME /dev/vda | wc -l) == 1 ]]
[[ $(cat /etc/hostname) == archelinux ]]
test -d /sys/firmware/efi
export PYTHONPATH=/usr/share/arche/installer
if [[ -r $share/mirrorlist ]]; then
  cp "$share/mirrorlist" /etc/pacman.d/mirrorlist
fi
if [[ -r $share/cache-server ]]; then
  # Test-only: fetch packages from the test host's cache first and never time out.
  sed -i '/^\[options\]/a DisableDownloadTimeout' /etc/pacman.conf
  sed -i "/^\[\(core\|extra\|multilib\)\]/a CacheServer = $(< "$share/cache-server")" /etc/pacman.conf
fi
if [[ -d $share/localrepo ]]; then
  # Test-only: unpublished packages from this checkout take priority over the channel.
  sed -i '0,/^\[core\]/s//[arche-local]\nSigLevel = Optional TrustAll\nServer = file:\/\/\/run\/arche-test\/localrepo\n\n[core]/' /etc/pacman.conf
  pacman -Sy
fi
python -P - <<'PY'
import asyncio
import json
from pathlib import Path
from archinstall.lib.disk.device_handler import device_handler
from archinstall.lib.disk.default_layouts import suggest_single_disk_layout
from archinstall.lib.models.device import DiskLayoutConfiguration, DiskLayoutType, FilesystemType

device = device_handler.get_device(Path('/dev/vda'))
layout = asyncio.run(suggest_single_disk_layout(device, filesystem_type=FilesystemType.XFS, separate_home=False))
config = {
    'kernels': ['linux-lts'],
    'bootloader_config': {'bootloader': 'Systemd-boot', 'uki': False, 'removable': False},
    'users': [{'username': 'tester', 'sudo': True, 'enc_password': '!'}],
    'disk_config': DiskLayoutConfiguration(DiskLayoutType.Default, [layout]).json(),
}
if Path('/run/arche-test/candidate').exists():
    config['network_config'] = {'type': 'nm'}  # The published upgrade baseline uses NetworkManager.
else:
    del config['kernels']  # Exercise the default installed kernel choices on new media.
    del config['bootloader_config']  # And the default boot chain: themed GRUB, splash, greeter.
    if Path('/run/arche-test/desktop').exists():
        # Install another desktop profile the way the Profile menu sets it up, with its default greeter.
        from archinstall.lib.profile.profiles_handler import profile_handler
        name = Path('/run/arche-test/desktop').read_text().strip()
        greeter = profile_handler.get_profile_by_name(name).default_greeter_type
        config['profile_config'] = {'profile': {'main': 'Desktop', 'details': [name]},
                                    'gfx_driver': 'All open-source', 'greeter': greeter.value if greeter else None}
Path('/run/arche-qa.json').write_text(json.dumps(config))
PY
swayx=true
[[ ! -r $share/desktop || $(< "$share/desktop") == Sway ]] || swayx=false
/root/arche-install --silent --config /run/arche-qa.json --skip-ntp --skip-wkd --skip-wifi-check --skip-version-check
sed -i '/^\[arche-local\]$/,/^$/d' /mnt/etc/pacman.conf  # Test-only repository stays on the live medium.
if [[ ! -d $share/candidate ]]; then
  [[ $(uname -r) == *-lts && ! -e /usr/share/arche/repo ]]
  [[ $(arch-chroot /mnt pacman-conf --repo arche Server) == https://raw.githubusercontent.com/archelinux/archelinux/rolling-channel/stable ]]
  arch-chroot /mnt pacman -Q linux-lts linux-zen iwd android-tools android-udev libmtp fastfetch go gopls
  for service in iwd systemd-networkd systemd-resolved; do
    systemctl --root=/mnt is-enabled "$service"
  done
  if systemctl --root=/mnt is-enabled NetworkManager; then exit 1; fi
  arch-chroot /mnt adb version
  test -x /mnt/usr/bin/mtp-detect
  test -f /mnt/usr/lib/udev/rules.d/51-android.rules
  grep -Fxq 'WLANInterfaceType=station' /mnt/etc/systemd/network/80-arche-wifi.network
  for kernel in linux-lts linux-zen; do
    test -s "/mnt/boot/vmlinuz-$kernel"
    test -s "/mnt/boot/initramfs-$kernel.img"
    arch-chroot /mnt lsinitcpio "/boot/initramfs-$kernel.img" | grep -Fx usr/share/plymouth/themes/arche/arche.script
  done
  arch-chroot /mnt pacman -Q grub plymouth arche-boot-theme
  grep -Fx 'GRUB_THEME="/boot/grub/themes/arche/theme.txt"' /mnt/etc/default/grub
  grep -Fx 'GRUB_DISTRIBUTOR="archelinux"' /mnt/etc/default/grub
  grep -F "menuentry 'archelinux'" /mnt/boot/grub/grub.cfg
  grep -F "submenu 'Advanced options for archelinux'" /mnt/boot/grub/grub.cfg
  if grep -F 'archelinux Linux' /mnt/boot/grub/grub.cfg; then exit 1; fi
  test -f /mnt/boot/grub/themes/arche/theme.txt
  grep -F 'set theme=' /mnt/boot/grub/grub.cfg
  grep -E "linux.*vmlinuz-linux-zen.* splash" /mnt/boot/grub/grub.cfg
  grep -E '^HOOKS=.*plymouth' /mnt/etc/mkinitcpio.conf
  [[ $(arch-chroot /mnt plymouth-set-default-theme) == arche ]]
  test -L /mnt/etc/systemd/system/display-manager.service
  if [[ $swayx == true ]]; then
    arch-chroot /mnt pacman -Q arche-greeter greetd-tuigreet wiremix bluez
    systemctl --root=/mnt is-enabled greetd.service bluetooth.service
  else
    # A stock profile gets its own greeter and none of the archelinux Sway session.
    if arch-chroot /mnt pacman -Q arche-greeter; then exit 1; fi
    if arch-chroot /mnt pacman -Q arche-swayfx; then exit 1; fi
    test ! -e /mnt/home/tester/.config/sway
    test ! -e /mnt/home/tester/.zprofile
  fi
fi
cmp /mnt/usr/share/arche/zshrc /mnt/home/tester/.zshrc
[[ $(findmnt -no FSTYPE --mountpoint /mnt) == xfs ]]
[[ $(cat /mnt/etc/hostname) == archelinux ]]
arch-chroot /mnt pacman -Q arche-zsh neovim
if [[ $swayx == true ]]; then arch-chroot /mnt pacman -Q arche-swayfx swayfx; fi
arch-chroot /mnt pacman -Si arche/arche-cuda
if arch-chroot /mnt pacman -Q cuda; then exit 1; fi
cmp /mnt/usr/share/arche/skel/.config/nvim/colors/archevim.lua /mnt/home/tester/.config/nvim/colors/archevim.lua
arch-chroot /mnt getent passwd tester | grep -F /bin/zsh

# Autologin and the serial probe belong only to this disposable guest.
if [[ -f /mnt/etc/greetd/arche.toml ]]; then
  # Log in once through greetd; after logout the guest shows the login screen.
  printf '\n[initial_session]\nuser = "tester"\ncommand = "arche-session"\n' >> /mnt/etc/greetd/arche.toml
elif [[ ! -L /mnt/etc/systemd/system/display-manager.service ]]; then
  mkdir -p /mnt/etc/systemd/system/getty@tty1.service.d
  cat > /mnt/etc/systemd/system/getty@tty1.service.d/test.conf <<'GETTY'
[Service]
ExecStart=
ExecStart=-/usr/bin/agetty --autologin tester --noclear %I $TERM
GETTY
fi
cat > /mnt/usr/local/bin/arche-qa-desktop <<'CHECK'
#!/usr/bin/env bash
set -eu
exec > /dev/ttyS0 2>&1
trap 'journalctl -b -u getty@tty1.service -u display-manager.service -n 80 --no-pager' ERR
[[ $(uname -n) == archelinux ]]
XDG_RUNTIME_DIR=/run/user/$(id -u tester)
export XDG_RUNTIME_DIR
# Sway logs in through greetd (or, on the 2.0 baseline, the TTY); stock profiles stop at their greeter.
swayx=false
if [[ -f /etc/greetd/arche.toml || ! -L /etc/systemd/system/display-manager.service ]]; then swayx=true; fi
if [[ $swayx == true ]]; then
  for _ in {1..100}; do
    SWAYSOCK=$(find "$XDG_RUNTIME_DIR" -maxdepth 1 -name 'sway-ipc.*.sock' -print -quit 2>/dev/null || true)
    if [[ -S $SWAYSOCK ]] && pgrep -u tester -x waybar; then break; fi
    sleep 1
  done
  test -S "$SWAYSOCK"
  pgrep -u tester -x waybar
  runuser -u tester -- env XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" SWAYSOCK="$SWAYSOCK" swaymsg -t get_outputs
else
  for _ in {1..120}; do
    if systemctl is-active -q display-manager.service; then break; fi
    sleep 1
  done
  systemctl is-active display-manager.service
fi
if [[ -f /etc/tmpfiles.d/arche-resolved.conf ]]; then
  for service in iwd systemd-networkd systemd-resolved; do
    systemctl is-active "$service"
  done
  test "$(readlink /etc/resolv.conf)" = ../run/systemd/resolve/stub-resolv.conf
  for _ in {1..30}; do
    if getent ahostsv4 archlinux.org; then break; fi
    sleep 1
  done
  getent ahostsv4 archlinux.org
fi
echo ARCHE_DESKTOP_READY
if [[ -L /etc/systemd/system/display-manager.service ]]; then
  grep -qw splash /proc/cmdline
  grep -qw quiet /proc/cmdline
  test "$(systemctl show -P Result plymouth-quit-wait.service)" = success
  if [[ -f /etc/greetd/arche.toml ]]; then
    sleep 20  # The host captures the desktop before logout.
    runuser -u tester -- env XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" SWAYSOCK="$SWAYSOCK" swaymsg exit || true
    for _ in {1..60}; do
      if pgrep -x tuigreet; then break; fi
      sleep 1
    done
    pgrep -x tuigreet
  else
    sleep 20  # Let the greeter draw before the host captures it.
  fi
  echo ARCHE_GREETER_READY
fi
CHECK
chmod 755 /mnt/usr/local/bin/arche-qa-desktop
cat > /mnt/etc/systemd/system/arche-test-desktop.service <<'UNIT'
[Unit]
After=systemd-user-sessions.service
[Service]
Type=oneshot
ExecStart=/usr/local/bin/arche-qa-desktop
[Install]
WantedBy=multi-user.target
UNIT
arch-chroot /mnt systemctl enable arche-test-desktop.service
if [[ -d $share/candidate ]]; then
  # Snapshot and test service exist only in the disposable signed-channel rehearsal.
  cp -a "$share/candidate" /mnt/var/tmp/arche-candidate
  cp "$share/release.asc" /mnt/var/tmp/arche-release.asc
  install -m755 "$share/upgrade.sh" /mnt/usr/local/bin/arche-qa-upgrade
  cat > /mnt/etc/systemd/system/arche-test-upgrade.service <<'UNIT'
[Unit]
After=arche-test-desktop.service network-online.target
Requires=arche-test-desktop.service
Wants=network-online.target
[Service]
Type=oneshot
TimeoutStartSec=1800
ExecStart=/usr/local/bin/arche-qa-upgrade
[Install]
WantedBy=multi-user.target
UNIT
  arch-chroot /mnt systemctl enable arche-test-upgrade.service
fi
sync
