"""Archelinux choices for the archinstall guided workflow."""
from configparser import ConfigParser
import shutil
import subprocess

from archinstall.lib.menu.helpers import Selection
from archinstall.tui.menu_item import MenuItem, MenuItemGroup
from archinstall.tui.result import ResultType

DESKTOP_CONTROLS = ['wiremix', 'bluez', 'bluez-utils']
FLATHUB_APPS = {'spotify': 'com.spotify.Client', 'google-chrome': 'com.google.Chrome'}

BROWSER_DEFAULTS = {
    'firefox': ('firefox.desktop', 'firefox'),
    'google-chrome': ('com.google.Chrome.desktop', '/usr/local/bin/arche-chrome'),
}

# Every desktop shares the same key bindings, bar, launcher, notifications and locking.
DESKTOP_COMMON = 'foot fuzzel mako swaybg waybar python iproute2 swayidle swaylock xorg-xwayland xdg-desktop-portal-gtk grim slurp wl-clipboard librsvg brightnessctl wireplumber playerctl pipewire pipewire-pulse pipewire-alsa ttf-jetbrains-mono-nerd ttf-nerd-fonts-symbols-mono noto-fonts noto-fonts-emoji'.split()
# The desktop decides what the login screen starts. 'none' keeps the text console login.
DESKTOPS = {
    'arche-swayfx': 'SwayFX   Sway with backdrop blur and rounded corners (default)',
    'sway': 'Sway     The stock i3-compatible tiling compositor',
    'niri': 'Niri     Scrollable tiling: windows open in columns on an endless strip',
    'hyprland': 'Hyprland Dynamic tiling with animations, configured in Lua',
}
NO_DESKTOP = 'none'
DEFAULT_DESKTOP = 'arche-swayfx'
DESKTOP_NAMES = {'arche-swayfx': 'SwayFX', 'sway': 'Sway', 'niri': 'Niri', 'hyprland': 'Hyprland'}
DESKTOP_SESSION = {'arche-swayfx': 'sway', 'sway': 'sway', 'niri': 'niri', 'hyprland': 'hyprland'}
DESKTOP_PACKAGES = {
    'arche-swayfx': ['xdg-desktop-portal-wlr'],
    'sway': ['xdg-desktop-portal-wlr'],
    'niri': ['xwayland-satellite', 'xdg-desktop-portal-gnome'],
    'hyprland': ['xdg-desktop-portal-hyprland', 'hyprpolkitagent'],
}
# Login shell for new accounts: label, path, packages.
SHELLS = {
    'zsh': ('Zsh with Oh My Zsh, the bureau theme, autosuggestions and syntax highlighting (default)', '/bin/zsh', ['arche-zsh']),
    'zsh-plain': ('Zsh without a framework, with the Arche directory and environment hooks', '/bin/zsh', ['zsh', 'zsh-completions']),
    'bash': ('Bash with completion and the Arche directory and environment hooks', '/bin/bash', ['bash-completion']),
    'fish': ('Fish with the Arche directory and environment hooks', '/usr/bin/fish', ['fish']),
}
DEFAULT_SHELL = 'zsh'
SHELL_NAMES = {'zsh': 'Zsh with Oh My Zsh', 'zsh-plain': 'Zsh', 'bash': 'Bash', 'fish': 'Fish'}
FISH_CONFIG = '''# Interactive-only Arche hooks. Add your own settings below.
if status is-interactive
    command -q nvim; and set -gx EDITOR nvim
    command -q fd; and set -gx FZF_DEFAULT_COMMAND 'fd --type f --hidden --exclude .git'
    command -q zoxide; and zoxide init --cmd cd fish | source
    command -q direnv; and direnv hook fish | source
end
'''
ALWAYS_INSTALLED = [
    'arche-workspace-defaults', 'arche-maintenance', 'iwd', 'fastfetch',
    'android-tools', 'android-udev', 'libmtp',
]
TOOLS = {
    'arche-base': 'Full system profile: Zen and LTS kernels and headers, base-devel, firmware and XFS tuning',
    'arche-tui-stack': 'Full terminal desktop: Sway, Foot, tmux, Neovim, language servers and CLI tools',
    'arche-agentic-core': 'Developer runtimes: Python, Go, uv, Bun, cargo-binstall, ast-grep and tree-sitter CLI',
    'arche-agent-desktop': 'Detachable graphical desktops for local computer-use agents',
    'arche-cuda': 'NVIDIA bundle: full base profile, open DKMS driver, CUDA and cuDNN (large Arch downloads)',
    'tmux': 'Terminal multiplexer', 'neovim': 'LazyVim editor with the archevim colorscheme (first launch downloads plugins)',
    'foot': 'Wayland terminal',
    'bat': 'File viewer with syntax highlighting', 'eza': 'Directory listings',
    'ripgrep': 'Search file contents', 'fd': 'Find files', 'fzf': 'Fuzzy finder',
    'zoxide': 'Directory jumping', 'direnv': 'Per-project environments',
    'git': 'Version control', 'git-delta': 'Readable terminal diffs',
    'lazygit': 'Interactive Git client', 'github-cli': 'GitHub CLI (gh)',
    'arche-waybar-github': 'GitHub PR and issue notifications for Waybar (includes gh)',
    'yazi': 'Terminal file manager with removable drive controls', 'btop': 'Interactive system monitor',
    'firefox': 'Mozilla Firefox (Arch package)',
    'google-chrome': 'Google Chrome Stable (Google binary via Flathub)',
    'spotify': 'Spotify desktop app (Flathub)',
    'spotify-player': 'Terminal Spotify client (Premium required)',
    'jq': 'JSON queries', 'yq': 'YAML queries',
    'wl-clipboard': 'Wayland clipboard', 'xclip': 'X11 clipboard',
    'paru': 'Arch User Repository helper',
    'worktrunk': 'Agent workflows: isolate tasks in Git worktrees (wt)',
    'herdr': 'Agent workflows: manage parallel sessions in a terminal',
    'lazyagents': 'Agent workflows: browse sessions, manage skills and check usage',
    'difftastic': 'Agent workflows: review syntax-aware diffs (difft)',
    'playwright': 'Agent workflows: run browser tests (browser setup is separate)',
    'openspec': 'Agent workflows: keep specs and acceptance criteria in the project',
    'beads': 'Agent workflows: track tasks and their dependencies (bd)',
    'ccusage': 'Agent workflows: report token usage from local session logs',
    'base-devel': 'Arch package building tools', 'python': 'Python runtime',
    'go': 'Go toolchain',
    'uv': 'Python project manager', 'bun': 'JavaScript runtime',
    'cargo-binstall': 'Install Rust binaries', 'ast-grep': 'Structural code search',
    'tree-sitter-cli': 'Parser development tools', 'gopls': 'Go language server',
    'lua-language-server': 'Lua language server', 'basedpyright': 'Python language server',
    'rust-analyzer': 'Rust language server', 'ollama': 'Local model runtime',
    'llama.cpp': 'GGUF inference tools', 'cuda': 'NVIDIA compute toolkit',
    'cudnn': 'NVIDIA neural network library', 'nvidia-open-dkms': 'NVIDIA open kernel modules',
}
DEFAULT_TOOLS = 'tmux neovim bat eza ripgrep fd fzf zoxide direnv git git-delta lazygit jq base-devel go'.split()

# Keep kernel and udev chatter off the screen; errors and the splash still show.
ROOT_FILESYSTEMS = ('xfs', 'btrfs', 'ext4')
QUIET_BOOT = ['loglevel=3', 'rd.udev.log_level=3']
GRUB_THEME_DIR = 'boot/grub/themes/arche'
GRUB_SETTINGS = {
    'GRUB_DISTRIBUTOR': '"archelinux"',
    'GRUB_TIMEOUT': '3',
    'GRUB_GFXMODE': '"1920x1080,1280x720,auto"',
    'GRUB_THEME': f'"/{GRUB_THEME_DIR}/theme.txt"',
}


def installation_review(config):
    from archinstall.lib.models.config import SummaryLevel
    from archinstall.lib.models.device import DiskLayoutType, EncryptionType

    disk = config.disk_config
    lines = []
    if disk.config_type == DiskLayoutType.Pre_mount:
        lines.append(f'Install into the existing mount at {disk.mountpoint}.')
        lines.append('The existing storage layout determines encryption.')
    else:
        actions = {'create': 'Create', 'modify': 'Reformat', 'delete': 'Delete', 'existing': 'Keep'}
        for device in disk.device_modifications:
            action = 'Erase partition table' if device.wipe else 'Use existing partition table'
            lines.append(f'{device.device_path}   {action}')
            for part in device.partitions:
                detail = [str(part.dev_path or part.start.format_highest() + ' offset'),
                          actions[part.status.value], part.length.format_highest()]
                if part.fs_type:
                    detail.append(part.fs_type.value)
                if part.mountpoint:
                    detail.append(str(part.mountpoint))
                lines.append('  ' + '   '.join(detail))
        if disk.lvm_config:
            lines.extend(disk.lvm_config.summary(SummaryLevel.DETAILED))
        encryption = disk.disk_encryption
        if encryption and encryption.encryption_type != EncryptionType.NO_ENCRYPTION:
            lines.extend(encryption.summary(SummaryLevel.DETAILED))
            for volume in [*encryption.partitions, *encryption.lvm_volumes]:
                lines.append(f'  Encrypt {volume.mountpoint or volume.dev_path or volume.obj_id}')
        else:
            lines.append('Installer disk encryption is off.')

    lines.extend(['', f'New accounts use {SHELL_NAMES[chosen_shell(config)]}.',
                  desktop_summary(config),
                  boot_summary(config),
                  *(['Snapshots: Snapper takes hourly snapshots and one before and after every package update'
                     + ('; GRUB lists them under the snapshots submenu.' if uses_grub(config) else '.')]
                    if snapper_snapshots(config) else []),
                  'Kernels: ' + ', '.join(config.kernels),
                  'Always installed: ' + ', '.join(ALWAYS_INSTALLED),
                  'Arche tools: ' + (', '.join(config.arche_tools) or 'none')])
    lines.append(f'Hostname: {config.hostname}   Time zone: {config.timezone}')
    for settings in (config.auth_config, config.network_config, config.bootloader_config, config.profile_config,
                     config.locale_config, config.swap, config.app_config):
        if settings:
            lines.extend(settings.summary(SummaryLevel.BASIC))
    if config.packages:
        lines.append('Additional packages: ' + ', '.join(config.packages))
    if config.services:
        lines.append('Enable services: ' + ', '.join(config.services))
    if config.custom_commands:
        lines.append(f'Run {len(config.custom_commands)} custom post-install commands from the supplied configuration.')
    lines.append('Packages download from signed Arche and Arch repositories. Selected Flatpaks download from Flathub.')
    return '\n'.join(lines)


async def select_desktop(preset):
    items = [MenuItem(label, value=name) for name, label in DESKTOPS.items()]
    items.append(MenuItem('None     Console only: log in on the text console', value=NO_DESKTOP))
    group = MenuItemGroup(items, sort_items=False)
    group.set_selected_by_value(preset)
    result = await Selection(group, header='Choose the desktop the login screen starts. All of them share the same keys: '
                             'Alt+Return terminal, Alt+D launcher, Alt+h/j/k/l focus. Your own config files override every default.',
                             allow_skip=True).show()
    return result.get_value() if result.type_ == ResultType.Selection else preset


def preview_desktop(item):
    name = item.value
    if name in DESKTOPS:
        return DESKTOPS[name].split(maxsplit=1)[1] + '\nStarted by the tuigreet login screen. Press F2 there to pick another installed session.'
    return 'No graphical desktop. New users log in on the text console.'


async def select_shell(preset):
    group = MenuItemGroup([MenuItem(label, value=name) for name, (label, _, _) in SHELLS.items()], sort_items=False)
    group.set_selected_by_value(preset)
    result = await Selection(group, header='Login shell for new accounts. Every choice gets the same directory jumping (cd uses zoxide) and per-project environments (direnv).',
                             allow_skip=True).show()
    return result.get_value() if result.type_ == ResultType.Selection else preset


def parse_shell(args_config):
    shell = args_config.get('arche_shell', DEFAULT_SHELL)
    if shell not in SHELLS:
        raise ValueError(f'Unknown shell {shell!r}; choose one of {", ".join(SHELLS)}')
    return shell


def chosen_shell(config):
    shell = getattr(config, 'arche_shell', DEFAULT_SHELL)
    return shell if shell in SHELLS else DEFAULT_SHELL


def split_desktop(args_config, tools):
    """Return the desktop choice and the remaining tools.

    Configurations written by 2.0 and earlier listed the desktop among the
    tools; an empty tool list there meant a console install.
    """
    listed = [name for name in DESKTOPS if name in tools]
    tools = [name for name in tools if name not in DESKTOPS]
    if 'arche_desktop' in args_config:
        choice = args_config['arche_desktop'] or NO_DESKTOP
    elif 'arche_tools' in args_config:
        choice = listed[0] if listed else NO_DESKTOP
    else:
        choice = DEFAULT_DESKTOP
    if choice != NO_DESKTOP and choice not in DESKTOPS:
        raise ValueError(f'Unknown desktop {choice!r}; choose one of {", ".join([*DESKTOPS, NO_DESKTOP])}')
    return choice, tools


def chosen_desktop(config):
    choice = getattr(config, 'arche_desktop', NO_DESKTOP)
    return choice if choice in DESKTOPS else None


def session_name(config):
    """The compositor arche-session starts, or None for a console install."""
    if desktop := chosen_desktop(config):
        return DESKTOP_SESSION[desktop]
    for name in ('arche-swayfx', 'sway', 'arche-tui-stack', 'niri', 'hyprland'):
        if name in config.arche_tools + config.packages:
            return {'niri': 'niri', 'hyprland': 'hyprland'}.get(name, 'sway')
    return None


def desktop_summary(config):
    if desktop := chosen_desktop(config):
        return f'Desktop: {DESKTOP_NAMES[desktop]}, started by the login screen.'
    if session := session_name(config):
        return f'Desktop: none chosen; {session} from the selected software starts at the login screen.'
    return 'Desktop: none. Log in on the text console.'


async def select_tools(preset):
    group = MenuItemGroup([MenuItem(f'{name}  {description}', value=name)
                           for name, description in TOOLS.items()], sort_items=False)
    group.set_selected_by_value(preset)
    result = await Selection(group, header='Space toggles a tool. Choose the desktop under Desktop; every desktop includes Foot, Fuzzel, Waybar, audio, screen sharing and locking.',
                             multi=True, enable_filter=True, allow_skip=True, allow_reset=True).show()
    if result.type_ == ResultType.Reset:
        return []
    return result.get_values() if result.type_ == ResultType.Selection else preset


def normalize_tools(tools):
    if not isinstance(tools, list) or not all(isinstance(name, str) for name in tools):
        raise ValueError('Invalid Arche software selection')
    aliases = {'bun-bin': 'bun', 'basedpyright-bin': 'basedpyright', 'alacritty': 'foot'}
    return list(dict.fromkeys(aliases.get(name, name) for name in tools))


def validate_tools(tools):
    if not isinstance(tools, list) or any(name not in TOOLS for name in tools):
        raise ValueError('Invalid Arche software selection')


def root_layout_error(layout):
    """Reject incompatible plans before archinstall performs disk operations."""
    from archinstall.lib.models.device import DiskLayoutType, FilesystemType, ModificationStatus

    if layout is None:
        return None
    if layout.config_type == DiskLayoutType.Pre_mount:
        mounted = subprocess.run(
            ['findmnt', '--noheadings', '--output', 'FSTYPE', '--mountpoint', str(layout.mountpoint)],
            capture_output=True, text=True, check=False,
        )
        if mounted.returncode == 0 and mounted.stdout.strip() in ROOT_FILESYSTEMS:
            return None
        return 'Mount an XFS, Btrfs or ext4 root filesystem at the installation mountpoint.'
    volumes = [part for device in layout.device_modifications for part in device.partitions]
    if layout.lvm_config:
        volumes.extend(layout.lvm_config.get_all_volumes())
    roots = [vol for vol in volumes if vol.status != ModificationStatus.DELETE and vol.is_root()]
    if len(roots) != 1 or roots[0].fs_type not in (FilesystemType.XFS, FilesystemType.BTRFS, FilesystemType.EXT4):
        return 'Archelinux needs one XFS, Btrfs or ext4 root filesystem mounted at /.'
    return None


def selected_browser(config):
    for name in config.arche_tools:
        if name in BROWSER_DEFAULTS:
            return name
    if 'firefox' in config.packages:
        return 'firefox'
    return None


def bootloader_name(config):
    settings = config.bootloader_config
    return settings.bootloader.value if settings else None


def themed_splash(config):
    settings = config.bootloader_config
    return bool(settings and settings.plymouth and settings.plymouth.value == 'arche')


def uses_grub(config):
    return bootloader_name(config) == 'Grub'


def boot_summary(config):
    loader = bootloader_name(config)
    if not loader or loader == 'No bootloader':
        return 'Boot: no bootloader is installed.'
    parts = [f'Boot: {loader}' + (' with the archelinux menu theme' if uses_grub(config) else '')]
    parts.append('archelinux splash' if themed_splash(config) else 'text boot messages')
    if login_screen(config):
        parts.append('tuigreet login screen')
    return ', '.join(parts) + '.'


def snapper_snapshots(config):
    """True when the installer sets up Snapper on a default Btrfs layout."""
    disk = getattr(config, 'disk_config', None)
    if disk is None or not disk.has_default_btrfs_vols():
        return False
    snapshots = disk.btrfs_options.snapshot_config if disk.btrfs_options else None
    return snapshots is not None and snapshots.snapshot_type.value == 'Snapper'


def login_screen(config):
    """A graphical session gets the greeter; console installs keep the TTY login."""
    return session_name(config) is not None


def package_plan(config):
    validate_tools(config.arche_tools)
    tools = ['flatpak' if name in FLATHUB_APPS else name for name in config.arche_tools]
    packages = [*ALWAYS_INSTALLED, *SHELLS[chosen_shell(config)][2], *tools]
    desktops = [name for name in DESKTOPS if name == chosen_desktop(config) or name in config.packages]
    for desktop in desktops:
        packages.append(desktop)
        packages.extend(DESKTOP_PACKAGES[desktop])
    if 'arche-swayfx' in packages and 'sway' in packages:
        packages.remove('sway')
    if snapper_snapshots(config):
        # Snapshot before and after every pacman transaction, not only hourly.
        packages.append('snap-pac')
    if themed_splash(config) or uses_grub(config):
        packages.append('arche-boot-theme')
    if uses_grub(config):
        packages.append('grub')
    if login_screen(config):
        packages.append('arche-greeter')
    if desktops:
        packages.extend(DESKTOP_COMMON)
    if desktops or 'arche-tui-stack' in packages + config.packages:
        packages.extend(DESKTOP_CONTROLS)
    if 'yazi' in packages + config.packages:
        packages.append('udisks2')
    if {'ollama', 'llama.cpp'}.intersection(packages + config.packages):
        packages.append('arche-inference-defaults')
    if 'neovim' in packages or 'neovim' in config.packages:
        packages.extend(['arche-neovim-parsers', 'go', 'gopls', 'git', 'unzip', 'gcc', 'tree-sitter-cli', 'ripgrep', 'fd'])
        packages.extend('tree-sitter-' + lang for lang in ('lua', 'c', 'vim', 'vimdoc', 'query', 'python', 'rust'))
    if {'arche-cuda', 'nvidia-open-dkms'}.intersection(packages + config.packages):
        packages.extend(kernel + '-headers' for kernel in config.kernels)
        packages.append('nvidia-utils')
    if selected_browser(config):
        packages.append('xdg-utils')
    return list(dict.fromkeys(packages))


def prepare_channel():
    subprocess.run(['arche-enable-rolling'], check=True)


def configure_browser(target, browser):
    desktop_id, command = BROWSER_DEFAULTS[browser]
    if browser == 'google-chrome':
        launcher = target / command.lstrip('/')
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text('#!/bin/sh\nexec /usr/bin/flatpak run com.google.Chrome "$@"\n')
        launcher.chmod(0o755)

    profile = target / 'etc/profile.d/arche-browser.sh'
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(f'export BROWSER="${{BROWSER:-{command}}}"\n')

    associations = target / 'etc/xdg/mimeapps.list'
    associations.parent.mkdir(parents=True, exist_ok=True)
    mimeapps = ConfigParser(interpolation=None, delimiters=('=',))
    mimeapps.optionxform = str
    mimeapps.read(associations)
    if not mimeapps.has_section('Default Applications'):
        mimeapps.add_section('Default Applications')
    for mime_type in ('x-scheme-handler/http', 'x-scheme-handler/https', 'text/html'):
        mimeapps['Default Applications'][mime_type] = f'{desktop_id};'
    with associations.open('w') as output:
        mimeapps.write(output, space_around_delimiters=False)


def set_shell_variables(path, settings):
    """Set KEY=value lines in a shell-style file, replacing active or commented entries."""
    written = set()
    lines = []
    for line in path.read_text().splitlines() if path.exists() else []:
        key = line.lstrip('# \t').split('=', 1)[0].strip()
        if '=' not in line or key not in settings:
            lines.append(line)
        elif key not in written:
            lines.append(f'{key}={settings[key]}')
            written.add(key)
    lines.extend(f'{key}={value}' for key, value in settings.items() if key not in written)
    path.write_text('\n'.join(lines) + '\n')


def configure_boot(installation, config):
    """Theme GRUB and quiet the boot before archinstall writes the bootloader entries."""
    target = installation.target
    for parameter in QUIET_BOOT:
        if parameter not in installation._kernel_params:
            installation._kernel_params.append(parameter)
    if uses_grub(config):
        theme = target / GRUB_THEME_DIR
        shutil.copytree(target / 'usr/share/grub/themes/arche', theme, dirs_exist_ok=True)
        defaults = target / 'etc/default/grub'
        defaults.parent.mkdir(parents=True, exist_ok=True)
        set_shell_variables(defaults, GRUB_SETTINGS)


def prepare_target(installation, config):
    target = installation.target
    packages = package_plan(config)
    installation.add_additional_packages(packages)
    configure_boot(installation, config)
    installation.arch_chroot('arche-enable-rolling', peek_output=True)
    apps = [FLATHUB_APPS[name] for name in config.arche_tools if name in FLATHUB_APPS]
    if apps:
        installation.arch_chroot('flatpak remote-add --system --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo')
        installation.arch_chroot('flatpak install --system --noninteractive flathub ' + ' '.join(apps), peek_output=True)
    browser = selected_browser(config)
    if browser:
        configure_browser(target, browser)
    shutil.copytree(target / 'usr/share/arche/skel', target / 'etc/skel', dirs_exist_ok=True)
    # /etc/os-release can be a vendor symlink. Replace the link itself.
    identity = target / 'etc/os-release'
    identity.unlink(missing_ok=True)
    shutil.copyfile('/etc/os-release', identity)
    shell = chosen_shell(config)
    if shell == 'zsh':
        shutil.copyfile(target / 'usr/share/arche/zshrc', target / 'etc/skel/.zshrc')
    if shell == 'fish':
        fish = target / 'etc/skel/.config/fish/config.fish'
        fish.parent.mkdir(parents=True, exist_ok=True)
        fish.write_text(FISH_CONFIG)
    installation.arch_chroot('useradd -D -s ' + SHELLS[shell][1])
    installation.enable_service('paccache.timer')
    if 'arche-greeter' in packages:
        installation.enable_service('greetd.service')
        session = target / 'etc/arche/session'
        session.parent.mkdir(parents=True, exist_ok=True)
        session.write_text(session_name(config) + '\n')
    if 'bluez' in packages:
        installation.enable_service('bluetooth.service')


def setup_network(installation, config):
    from archinstall.lib.models.network import NicType

    mode = {
        NicType.ISO: 'copy',
        NicType.IWD: 'fresh',
        NicType.MANUAL: 'manual',
    }[config.type if config else NicType.ISO]
    subprocess.run(['bash', '/usr/share/arche/install-network', str(installation.target), mode], check=True)
    if mode == 'manual':
        for nic in config.nics:
            installation.configure_nic(nic)
