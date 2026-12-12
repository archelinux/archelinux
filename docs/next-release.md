# archelinux rolling installer

The USB boots Linux LTS with networking firmware and starts the installer. Connect to the internet so it can fetch the software you select. Back up files on the destination disk before starting.

**What's new.** The installer is restyled: pitch black and keyboard-driven, with install output kept in `/var/log/archinstall/install.log` and only the stages on screen. The boot menu, splash and login screen are themed, and the system calls itself archelinux everywhere.

**Desktops.** **Profile** offers every desktop Arch's installer offers. Sway is selected by default and comes with the archelinux keys, bar and login screen. Other desktops install exactly as stock Arch would, with their own login screen and configuration.

**What you get.** Sway opens an i3-style Sway desktop with Foot, LazyVim for Neovim, tmux, bat, ripgrep, fd, fzf and zoxide. Choose the login shell in **Shell**: Zsh with the Oh My Zsh `bureau` prompt (default), plain Zsh, Bash or Fish. The installer shows the selected tools. You can change them. For a console system, choose **Minimal** in **Profile**. Paru, language servers, local model runtimes and CUDA are optional.

**Browser setup.** If you select Firefox or Google Chrome in the installer, new sessions can open links in that browser from the desktop and terminal. If you select both, the first one in your selection sets the default.

**What happens to the disk.** Choose the disk, the root filesystem and LUKS encryption in **Disks**. XFS is the default. Btrfs gets Snapper snapshots every hour and around each package update, bootable from the GRUB menu. ext4 is also available. Review which disks and partitions will be erased or formatted before confirming. Package rollback restores individual versions available in the local cache. Keep a separate backup for your files and system recovery.

**Your first login.** On Sway, press Alt+Enter for Foot and Alt+D for the launcher. Use Ctrl+H/J/K/L to move between Neovim splits and tmux panes. Edit your prompt in `~/.zshrc` and your desktop shortcuts in `~/.config/sway/config`. Packages distribute templates under `/usr/share/arche`; your account owns the copies in your home directory.

Physical GPU, external-display, Wi-Fi and suspend behavior depends on the machine. Alternate consoles are available on TTY2 through TTY6.

On first launch, Neovim downloads LazyVim plugins, including Mason for language servers and editor tools. Keep the internet connection active until setup finishes. Change the default `archevim` colorscheme in `~/.config/nvim/lua/plugins/colors.lua`.

**Optional bundles.** The installer fetches the selected bundles from the signed archelinux channel. Select `arche-base`, `arche-tui-stack`, `arche-agentic-core`, or `arche-cuda` in **Software**, or install them later with pacman. CUDA, cuDNN and NVIDIA drivers download from official Arch mirrors when selected.

**Fixed.** The 2026.12.03 ISO had five corrupted files in its live image: an AMD GPU firmware file and the igbvf, carl9170, cw1200 and io_ti kernel modules. This affected only the USB session, not installed systems. The image is now built without the compression option that caused it, and every build checks its files against their packages.

Twin Blades wallpaper sourced from the [dharmx/walls collection](https://github.com/dharmx/walls/blob/e8d8a42e4fbecb2cf9619995edbc7ce19610bbd8/anime/aeb9uhrbr41a1.webp).

## Verify the download

Download the ISO, checksum, both signatures and release public key into a fresh directory. If the download is split, place all numbered parts together. Verify the signing-key fingerprint using a trusted source. Set `iso` to the ISO filename from the checksum file and run:

```sh
iso=$(awk 'NR == 1 { print $2 }' ./*.iso.sha256)
if [ ! -f "$iso" ]; then cat "$iso".part[0-9][0-9] > "$iso"; fi
gpg --show-keys --fingerprint archelinux-release-public.asc
gpg --import archelinux-release-public.asc
gpg --verify "$iso.sha256.sig" "$iso.sha256"
sha256sum -c "$iso.sha256"
gpg --verify "$iso.sig" "$iso"
```

Write the verified ISO to USB. Follow the [installation guide](https://github.com/archelinux/archelinux/blob/main/docs/getting-started.md) for the walkthrough.
