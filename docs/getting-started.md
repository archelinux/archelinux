# Getting started

[Back to archelinux](../README.md)

## Before you download

The recommended system is a keyboard-driven Sway desktop with Zsh, Oh My Zsh, Neovim and tmux. The USB boots to a console and needs internet access to install. The root filesystem is XFS by default, or Btrfs with snapshots or ext4 if you prefer. You can enable LUKS and choose your software. If you depend on booting filesystem snapshots, choose Btrfs: XFS and ext4 installs have individual cached-package rollback only.

## Install

The ISO starts the guided archelinux installer on TTY1. The rolling installer enables the signed stable channel at the end of setup. After your first login, run `sudo pacman -Syu` to update the installed system.

1. Download and verify the signed ISO as instructed on its release page, then write it to installation media.
2. Boot the console and connect to the network. To send all traffic through your own Xray server, set it under **Tunnel** in the installer. If the network must not see the installation either, turn the tunnel on before you connect; see [Tunnel](tunnel.md). Ethernet uses DHCP. For Wi-Fi, open `iwctl`, run `device list`, then run `station wlan0 scan`, `station wlan0 get-networks` and `station wlan0 connect "Your SSID"` with the device name from the list. Type `exit` to return to the console. The default install copies saved Wi-Fi profiles to the new system. Choose another mode under **Network** for fresh DHCP or manual addressing.
3. Open **Profile** to choose the desktop. **Sway**, the default, is SwayFX with the archelinux configuration: Alt+Return terminal, Alt+D launcher, Alt+h/j/k/l focus, Alt+1–9 workspaces, Foot, Fuzzel, Mako, Waybar, screen locking, media keys and region screenshots (`grim -g "$(slurp)" - | wl-copy --type image/png`). Every other desktop archinstall offers, such as GNOME, KDE Plasma, Hyprland or niri, installs as it does on Arch, with its own greeter and default configuration. Choose **Minimal** for a console system.
4. Open **Software** to toggle tools with Space. Optional tools include **github-cli** (`gh`), **yazi** (terminal file manager and removable drive controls), **btop** (system monitor) and **paru** (AUR helper). For unread GitHub PRs and issues on the Sway bar, select **arche-waybar-github**, then run `gh auth login` after login. If your token needs notification access, run `gh auth refresh -h github.com -s notifications`. Hover for thread titles or click to open your inbox. Choose **spotify** for the desktop app from Flathub or **spotify-player** for the terminal client (Spotify Premium required). You can select both. Choose **firefox** for Mozilla Firefox or **google-chrome** for Google Chrome Stable. Chrome is installed through the Flathub wrapper, which fetches Google's binary. Update Chrome with `flatpak update`. Select other packages in **Packages**.
5. Open **Shell** to choose the login shell for new accounts: Zsh with Oh My Zsh (default: the `bureau` theme and the plugins described below), plain Zsh, Bash or Fish. Each one gets `cd` with zoxide jumping and direnv. Edit `~/.zshrc`, `~/.bashrc` or `~/.config/fish/config.fish` to personalize it.
6. In **Disks**, select the target and layout, then the root filesystem: XFS (default), Btrfs or ext4. With Btrfs, the default subvolume layout gets Snapper snapshots every hour and before and after each package update, and the GRUB boot menu lists them so you can boot into an earlier state. Change or turn off snapshots under **Btrfs snapshots**. UEFI uses a separate FAT32 EFI partition. Configure LUKS encryption here if wanted and retain your passphrase. The installer does not choose a target disk for you.
7. Review kernels, bootloader, networking, locale, time zone and authentication. The default **Bootloader** is the themed GRUB menu with the archelinux boot splash. Choose systemd-boot or Limine, or turn the splash off, under **Bootloader**. Check the final configuration and selected disk before confirming. Formatting erases the selected partitions.
8. Reboot. The boot menu starts Zen after three seconds. If you enabled encryption, type the passphrase on the boot splash. Sign in on the login screen to start the desktop.

Release signing-key fingerprint:

    E446 C26A 0B7B A1A6 6A3D CC9F 7EC5 6400 3573 C80B

Verification commands and signed package-repository setup are included in the
release notes. The [public key](../keys/archelinux-release.asc) is also in this repository.

Run `fastfetch` to see system information. The recommended software selection includes Go and Neovim with `gopls` and `gofmt`. On first launch, Neovim downloads LazyVim plugins. Run `:Mason` in Neovim to manage language servers and other editor tools. Keep the internet connection active until setup finishes. Change the default `archevim` colorscheme in `~/.config/nvim/lua/plugins/colors.lua`.

## Sway controls

- Click the Waybar network indicator to open `iwctl`. On Arch, users in `wheel` or `network` can control iwd.
- Click the volume indicator to open Wiremix in Foot. Right-click to toggle mute or scroll to change the volume.
- Click the Bluetooth icon to open `bluetoothctl`. Use `power on`, `scan on` and `pair DEVICE_ADDRESS` to pair a device. If the adapter is missing or disappears after suspend, check `rfkill list bluetooth` and `journalctl -b -k` for driver or firmware messages. You can also try the other installed kernel.
- To enable keyboard layout switching in Sway, put your preferred XKB layouts in `~/.config/sway/keyboard.conf` and reload with **Alt+Shift+C**. For example, `input type:keyboard xkb_layout us,de` sets up US English and German. Press **Super+Space** or click the language indicator to cycle through your layouts. The first layout determines where the physical keys for Sway shortcuts are mapped.
Apps that follow the desktop color preference start in dark mode. To choose light mode for your account, run `gsettings set org.gnome.desktop.interface color-scheme prefer-light`. Run `gsettings reset org.gnome.desktop.interface color-scheme` to restore the desktop default.

## Android over USB

All installed profiles include Android file transfer and ADB tools. Connect an unlocked Android phone using a USB data cable and select **File transfer** on the phone. Run `arche-mtp shell` to keep the USB session open. At the prompt, use `ls` to see file and folder IDs, `cd FOLDER_ID` to enter a folder (or `cd` to go back to the top), `put LOCAL_FILE` to upload, and `get FILE_ID LOCAL_FILE` to download. Type `quit` when finished. The tool reads only the folder you list, and keeping the session open avoids USB resets between commands on some phones. For development, turn on USB debugging, approve the computer on the phone, and run `adb devices`.

## USB drives and SD cards

If you selected **yazi** during installation, start `yazi` and press **Shift+M** to open the drive menu. Pick a partition, press **m** to mount it, and press **Enter** to browse it. When finished, press **u** to unmount the partition or **e** to eject the drive. Wait for the operation to finish before unplugging it. UDisks handles access on demand.

On an existing install, update the workspace package and install `yazi` and `udisks2`. Copy the `mount.yazi` plugin directory from `/usr/share/arche/skel/.config/yazi/plugins/` into `~/.config/yazi/plugins/` and add the example binding from `/usr/share/arche/skel/.config/yazi/keymap.toml` to your own keymap. Keep any shortcuts you already use.

## The Zsh workspace

| What you want to do | How to use it |
| --- | --- |
| Accept a suggestion from command history | Press Right at the end of the command. Syntax highlighting colors the command as you type. |
| Find an earlier command | Type a fragment and press Up or Down. With fzf installed, Ctrl+R opens fuzzy history search. |
| Complete a package, path or Git branch | Press Tab. With fzf installed, fzf-tab lets you filter the matches. Arch’s zsh-completions package supplies additional completions. |
| Work with Git or pacman | `gst` shows Git status. Run `alias pacin` to see the pacman install shortcut before using it. |
| Edit a command to run with sudo | Press Esc twice. At an empty prompt this recalls the previous command and adds `sudo`. Review it before pressing Enter. |
| Unpack an archive or read a manual | Use `extract FILE`, or `man COMMAND` for a colored manual page in a supported pager. |

For paired brackets and quotes, add `autopair` to `plugins=(...)` in `~/.zshrc`. Add `you-should-use` for reminders about existing aliases. Oh My Zsh also ships integrations such as `docker`, `kubectl` and `vi-mode`. Run `omz plugin list` for the installed catalog. The installed zoxide and direnv integrations also load automatically when you select those tools. Open a new terminal after editing your plugin list.

## Agent workflows

In **Software**, filter for `agents` and select the tools you want. All are optional. The existing **tmux** choice also works for parallel sessions. On an installed system, update with `sudo pacman -Syu` and pass the selected package names to `sudo pacman -S`.

| Package | What to do with it |
| --- | --- |
| `worktrunk` | Run `wt switch --create topic` from a Git repo to give a task its own checkout. |
| `herdr` | Open `herdr` to manage parallel agent sessions and see which session needs input. |
| `lazyagents` | Open `lazyagents` to browse local sessions and manage skills across agents. |
| `difftastic` | Run `GIT_EXTERNAL_DIFF=difft git diff` to review local changes by syntax. |
| `playwright` | Run `playwright --version` to check the installed CLI. In a project with Playwright tests, use the project's pinned `npx playwright test` and follow its browser setup. Browser binaries are downloaded separately. |
| `openspec` | Run `openspec init` in a repo when you want to keep specs and acceptance criteria with the code. |
| `beads` | Run `bd init` in a repo when you want project-local task tracking with dependencies. |
| `ccusage` | Run `ccusage daily` to see usage recorded in local agent logs. |

Keep one task per worktree, run the agent in Herdr or tmux, and review its diff and test result before merging. Project setup, account sign-in and model selection happen when you use the tools. The installer adds no agent plugins, browser downloads or background services for these selections.

For a dedicated transcript search tool, see [CASS upstream](https://github.com/Dicklesworthstone/coding_agent_session_search) and its [license and redistribution terms](https://github.com/Dicklesworthstone/coding_agent_session_search/blob/v0.11.0/LICENSE).

## Recovery and maintenance

On an installed system with the stable channel enabled, run `sudo pacman -Syu` to update Arch and archelinux packages together. If your 2.0.0 installation still uses the bundled repository, follow the one-time channel setup in [Rolling updates](rolling-updates.md).

To start the LTS kernel, open **Advanced options for archelinux** in the boot menu. Press E on an entry to edit its kernel parameters for one boot, for example to remove `quiet splash` while troubleshooting.
TTY2–6 provide console access independently of the desktop.

For a package with an older version still in the local cache:

    sudo arche-rollback PACKAGE

Package rollback does not replace backups. Changes involving related libraries
may require coordinated downgrades.

## Your first few shortcuts

Follow [Your first ten minutes in archelinux](first-session.md) for a hands-on walkthrough.

| Action | Shortcut |
| --- | --- |
| Open a terminal | Alt + Return |
| Open the launcher | Alt + D |
| Move focus | Alt + H / J / K / L |
| Close the focused window | Alt + Shift + Q |
| Enter resize mode | Alt + R |
| Reload Sway configuration | Alt + Shift + C |
| Move between editor splits and Tmux panes | Ctrl + H / J / K / L |

The live USB and guided installation default to the hostname `archelinux`. Choose **Hostname** in the installer to set a different name.

Your prompt lives in `~/.zshrc`. Sway bindings live in `~/.config/sway/config`. Edit those files in your home directory. Pacman updates the packaged templates under `/usr/share/arche`, so your personal copies keep your changes.

## Check your hardware after the first login

- On a laptop, suspend and resume once. Check that the lock screen appears and that Wi-Fi, audio and brightness controls still work after unlocking.
- If you use a dock, plug it in, unplug it and reconnect it. Run `swaymsg -t get_outputs` to see which displays Sway detects, then move a window between them and check the scale.
- Start a screen share in the browser or meeting app you actually use. Choose an output and confirm a second participant can see it.
- On a hybrid-GPU laptop, repeat the display and screen-sharing checks with the external monitor attached. If Sway fails to start, switch to TTY2 with Ctrl+Alt+F2 and log in to inspect the journal with `journalctl -b`.

## Agent desktops

Select the optional **arche-agent-desktop** package to run computer-use tasks in their own Wayland desktops. Press **Super+Shift+A** to watch or take over a running desktop. Closing its viewer lets the desktop continue headless. See [Agent desktops](agent-desktops.md) for setup and the driver interface.
