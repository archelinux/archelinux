# archelinux rolling installer

The USB boots Linux LTS with networking firmware and starts the installer. Connect to the internet so it can fetch the software you select. Back up files on the destination disk before starting.

**What's new: the tunnel.** The installer has an optional **Tunnel** step. Enter a `vless://` link for your own Xray server (REALITY over TCP, IPv4 address) and the new system reaches the internet only through that server, from its first boot. A kill switch blocks all other traffic, also when the tunnel is down. Network cards get random MAC addresses, and the host name is not sent. Leave the step empty for a normal connection. On an installed system, run `sudo pacman -Syu arche-tunnel`, then `sudo arche-tunnel set`.

**Thanks to [dante-marshal](https://github.com/dante-marshal)**, who [asked for the tunnel](https://github.com/archelinux/archelinux/issues/25). Their request makes archelinux safer for everyone on a restricted or monitored network.

**Before you rely on the tunnel.** The live USB uses the network directly until you enter the link. To avoid that, turn the tunnel on before you connect. The network can still see that you use one server, when, and how much. Printers and other devices on your local network are out of reach while the tunnel is on, and Wi-Fi is joined with `iwctl` on every desktop. Read [what it can't hide](https://github.com/archelinux/archelinux/blob/main/docs/tunnel.md#what-it-cant-hide) first.

**Desktops.** **Profile** offers every desktop Arch's installer offers. Sway is selected by default and comes with the archelinux keys, bar and login screen. Other desktops install exactly as stock Arch would, with their own login screen and configuration.

**What you get.** Sway opens an i3-style Sway desktop with Foot, LazyVim for Neovim, tmux, bat, ripgrep, fd, fzf and zoxide. Choose the login shell in **Shell**: Zsh with the Oh My Zsh `bureau` prompt (default), plain Zsh, Bash or Fish. The installer shows the selected tools. You can change them. For a console system, choose **Minimal** in **Profile**. Paru, language servers, local model runtimes and CUDA are optional.

**Browser setup.** If you select Firefox or Google Chrome in the installer, new sessions can open links in that browser from the desktop and terminal. If you select both, the first one in your selection sets the default.

**What happens to the disk.** Choose the disk, the root filesystem and LUKS encryption in **Disks**. XFS is the default. Btrfs gets Snapper snapshots every hour and around each package update, bootable from the GRUB menu. ext4 is also available. Review which disks and partitions will be erased or formatted before confirming. Package rollback restores individual versions available in the local cache. Keep a separate backup for your files and system recovery.

**Your first login.** On Sway, press Alt+Enter for Foot and Alt+D for the launcher. Use Ctrl+H/J/K/L to move between Neovim splits and tmux panes. Edit your prompt in `~/.zshrc` and your desktop shortcuts in `~/.config/sway/config`. Packages distribute templates under `/usr/share/arche`; your account owns the copies in your home directory.

Physical GPU, external-display, Wi-Fi and suspend behavior depends on the machine. Alternate consoles are available on TTY2 through TTY6.

On first launch, Neovim downloads LazyVim plugins, including Mason for language servers and editor tools. Keep the internet connection active until setup finishes. Change the default `archevim` colorscheme in `~/.config/nvim/lua/plugins/colors.lua`.

**Optional bundles.** The installer fetches the selected bundles from the signed archelinux channel. Select `arche-base`, `arche-tui-stack`, `arche-agentic-core`, or `arche-cuda` in **Software**, or install them later with pacman. CUDA, cuDNN and NVIDIA drivers download from official Arch mirrors when selected.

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
