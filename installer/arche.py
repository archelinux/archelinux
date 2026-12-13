"""Archelinux choices for the archinstall guided workflow."""
from configparser import ConfigParser
from pathlib import Path
import re
import shutil
import subprocess
import sys

from archinstall.lib.log import logger
from archinstall.lib.menu.helpers import Input, Loading, Notify, Selection
from archinstall.tui.menu_item import MenuItem, MenuItemGroup
from archinstall.tui.result import ResultType

DESKTOP_CONTROLS = ['wiremix', 'bluez', 'bluez-utils']
FLATHUB_APPS = {'spotify': 'com.spotify.Client', 'google-chrome': 'com.google.Chrome'}

BROWSER_DEFAULTS = {
    'firefox': ('firefox.desktop', 'firefox'),
    'google-chrome': ('com.google.Chrome.desktop', '/usr/local/bin/arche-chrome'),
}

# Sway is the one desktop archelinux configures (SwayFX with our keys and bar).
# It replaces archinstall's stock Sway profile, which is never offered; the
# other stock desktop profiles install exactly as upstream.
SWAYX = 'Sway'
SWAYX_PACKAGES = ['arche-swayfx', 'xdg-desktop-portal-wlr', *DESKTOP_CONTROLS, *'foot fuzzel mako swaybg waybar python iproute2 swayidle swaylock xorg-xwayland xdg-desktop-portal-gtk grim slurp wl-clipboard librsvg brightnessctl wireplumber playerctl pipewire pipewire-pulse pipewire-alsa ttf-jetbrains-mono-nerd ttf-nerd-fonts-symbols-mono noto-fonts noto-fonts-emoji'.split()]
# Skel entries that configure the archelinux Sway session; other desktops never get them.
SWAYX_SKEL = {'.config/sway', '.config/waybar', '.config/foot', '.config/fuzzel', '.config/mako', '.zprofile', '.bash_profile'}
# 2.0 configurations listed the desktop among the tools.
LEGACY_DESKTOP_TOOLS = ('arche-swayfx', 'sway')
# Login shell for new accounts: label, path, packages.
SHELLS = {
    'zsh': ('Zsh with Oh My Zsh, the bureau theme, autosuggestions and syntax highlighting (default)', '/bin/zsh', ['arche-zsh']),
    'zsh-plain': ('Zsh without a framework, with the archelinux directory and environment hooks', '/bin/zsh', ['zsh', 'zsh-completions']),
    'bash': ('Bash with completion and the archelinux directory and environment hooks', '/bin/bash', ['bash-completion']),
    'fish': ('Fish with the archelinux directory and environment hooks', '/usr/bin/fish', ['fish']),
}
DEFAULT_SHELL = 'zsh'
SHELL_NAMES = {'zsh': 'Zsh with Oh My Zsh', 'zsh-plain': 'Zsh', 'bash': 'Bash', 'fish': 'Fish'}
FISH_CONFIG = '''# Interactive-only archelinux hooks. Add your own settings below.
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
    'arche-base': 'Zen and LTS kernels, base-devel, firmware',
    'arche-tui-stack': 'Sway, Foot, tmux, Neovim, CLI tools',
    'arche-agentic-core': 'Python, Go, uv, Bun, ast-grep',
    'arche-agent-desktop': 'Desktops for computer-use agents',
    'arche-cuda': 'NVIDIA open driver, CUDA, cuDNN',
    'tmux': 'Terminal multiplexer', 'neovim': 'LazyVim, archevim colours',
    'foot': 'Wayland terminal',
    'bat': 'File viewer with syntax highlighting', 'eza': 'Directory listings',
    'ripgrep': 'Search file contents', 'fd': 'Find files', 'fzf': 'Fuzzy finder',
    'zoxide': 'Directory jumping', 'direnv': 'Per-project environments',
    'git': 'Version control', 'git-delta': 'Readable terminal diffs',
    'lazygit': 'Interactive Git client', 'github-cli': 'GitHub CLI (gh)',
    'arche-waybar-github': 'GitHub notifications in Waybar',
    'yazi': 'Terminal file manager', 'btop': 'Interactive system monitor',
    'firefox': 'Web browser',
    'google-chrome': 'Web browser, Flathub',
    'spotify': 'Music, Flathub',
    'spotify-player': 'Spotify in the terminal',
    'jq': 'JSON queries', 'yq': 'YAML queries',
    'wl-clipboard': 'Wayland clipboard', 'xclip': 'X11 clipboard',
    'paru': 'AUR helper',
    'worktrunk': 'Agents: Git worktrees',
    'herdr': 'Agents: parallel sessions',
    'lazyagents': 'Agents: sessions and skills',
    'difftastic': 'Agents: syntax-aware diffs',
    'playwright': 'Agents: browser tests',
    'openspec': 'Agents: project specs',
    'beads': 'Agents: task tracker',
    'ccusage': 'Agents: token usage',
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
        lines.append(f'Mount: {disk.mountpoint}')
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
            lines.append('Encryption: off')

    lines.extend(['', f'New accounts use {SHELL_NAMES[chosen_shell(config)]}.',
                  boot_summary(config),
                  *(['Snapshots: Snapper, hourly and around package updates' + (', GRUB submenu' if uses_grub(config) else '')]
                    if snapper_snapshots(config) else []),
                  'Kernels: ' + ', '.join(config.kernels),
                  'Always installed: ' + ', '.join(ALWAYS_INSTALLED),
                  'Software: ' + (', '.join(config.arche_tools) or 'none')])
    lines.append(tunnel_summary(config))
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
        lines.append(f'Custom commands: {len(config.custom_commands)}')
    return '\n'.join(lines)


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


def split_desktop(tools):
    """Remove 2.0 desktop entries from the tools; report whether there were any."""
    remaining = [name for name in tools if name not in LEGACY_DESKTOP_TOOLS]
    return remaining, len(remaining) != len(tools)


def swayx_profile_config(gfx_driver=None):
    """The installer default: the Desktop profile with archelinux's Sway selected."""
    from archinstall.lib.hardware import GfxDriver
    from archinstall.lib.models.profile import ProfileConfiguration
    from archinstall.lib.profile.profiles_handler import profile_handler

    desktop = profile_handler.get_profile_by_name('Desktop')
    desktop.current_selection = [profile_handler.get_profile_by_name(SWAYX)]
    return ProfileConfiguration(desktop, gfx_driver or GfxDriver.AllOpenSource)


def resolve_profile(args_config, profile_config, legacy_desktop, tools):
    """Pick the profile for a configuration.

    A profile_config entry, even null, applies as in stock archinstall. 2.0
    configurations have none and chose the desktop in arche_tools; those
    with Sway, SwayFX or the terminal bundle get archelinux's Sway, the rest
    a console system. Without either key the default is archelinux's Sway.
    """
    if 'profile_config' in args_config:
        if not legacy_desktop or SWAYX in desktop_names(profile_config):
            return profile_config
        profile = profile_config.profile if profile_config else None
        if profile and profile.is_desktop_profile():
            from archinstall.lib.profile.profiles_handler import profile_handler

            profile.current_selection = [profile_handler.get_profile_by_name(SWAYX), *profile.current_selection]
            return profile_config
        return swayx_profile_config(profile_config.gfx_driver if profile_config else None)
    if 'arche_tools' in args_config and not legacy_desktop and 'arche-tui-stack' not in tools:
        return None
    return swayx_profile_config()


def desktop_names(profile_config):
    profile = profile_config.profile if profile_config else None
    return profile.current_selection_names() if profile and profile.is_desktop_profile() else []


def swayx_selected(config):
    return SWAYX in desktop_names(config.profile_config)


def arche_login(profile):
    """Sway on its own always uses the tuigreet login, so the greeter menu stays off."""
    return bool(profile) and profile.current_selection_names() == [SWAYX]


async def select_tools(preset):
    width = max(map(len, TOOLS))
    group = MenuItemGroup([MenuItem(f'{name:<{width}}  {description}', value=name)
                           for name, description in TOOLS.items()], sort_items=False)
    group.set_selected_by_value(preset)
    result = await Selection(group, header='Software',
                             multi=True, enable_filter=True, allow_skip=True, allow_reset=True).show()
    if result.type_ == ResultType.Reset:
        return []
    return result.get_values() if result.type_ == ResultType.Selection else preset


# The share link holds the server's secrets. It lives only in this process: never
# in ArchConfig, the saved configuration, the debug log or a command line.
TUNNEL_CONFIG = Path('/etc/xray/arche.json')
TUNNEL_HEADER = """Everything goes through your own Xray server, from the first boot on.
Optional. Leave the field empty for a normal connection.

Takes a vless:// link with REALITY and an IPv4 address. Until you enter one,
this live system uses the network directly."""
TUNNEL_ON_HEADER = """The tunnel is on. Leave the field empty to keep it, or enter a vless:// link
with REALITY and an IPv4 address for another server.

To install without a tunnel, restart the computer."""
TUNNEL_DIRECT_HEADER = """The tunnel is NOT on: this live system uses the network directly. The new
system gets the tunnel. Enter a vless:// link to try again, or leave the field
empty to go on like this.

To install without a tunnel, restart the computer."""
TUNNEL_DIRECT = 'The tunnel is NOT on. Traffic goes out directly.'
TUNNEL_FILES = [str(TUNNEL_CONFIG), '/etc/arche-tunnel/kill-switch.nft', '/etc/systemd/network/']


def tunnel_command(*args, link=None):
    return subprocess.run(['arche-tunnel', *args], input=link, capture_output=True, text=True, check=False)


def tunnel_error(result):
    return result.stderr.strip().removeprefix('arche-tunnel: ')


def goes_direct(status):
    """Whether the rules that are loaded let traffic go around the tunnel, from "arche-tunnel status"."""
    return not status.stdout.startswith(('Kill switch: ACTIVE', 'Kill switch: BLOCKING EVERYTHING'))


def live_tunnel():
    """The tunnel that the live system already uses. Turned on in the shell before the first connection, it
    keeps the whole installation off the local network; the new system gets the same one."""
    status = tunnel_command('status') if TUNNEL_CONFIG.exists() else None
    server = re.search(r'^Server: +(.+)$', status.stdout, re.M) if status else None
    return {'link': None, 'summary': server and server[1], 'connected': bool(server) and status.returncode == 0,
            'direct': bool(server) and goes_direct(status)}


TUNNEL = live_tunnel()


def tunnel_refusal(script, silent):
    """Why the new system would not get the tunnel of the live system, or an installation without questions would use
    the network without it."""
    if not shutil.which('arche-tunnel'):
        return None
    status = tunnel_command('status')
    if status.returncode == 3:  # no tunnel is configured
        return None
    if script != 'guided':
        return (f'This live system has a tunnel, and the "{script}" script would install a system without one.\n'
                'Run arche-install without this script, or restart the computer to install without a tunnel.')
    if (status.stdout.startswith('Kill switch: BLOCKING EVERYTHING') or 'does not match the configuration' in status.stdout
            or not re.search('^Server: ', status.stdout, re.M)):
        traffic = 'Traffic goes out directly.' if goes_direct(status) else 'Everything outside the tunnel is blocked.'
        return (f'The tunnel of this live system is damaged or half removed. {traffic}\n'
                'Run "arche-tunnel set" again, or restart the computer to install without a tunnel.')
    if silent and TUNNEL['direct']:
        return ('A tunnel is configured, but it is NOT on: this live system uses the network directly.\n'
                'Run "arche-tunnel set" again, or restart the computer to install without a tunnel.')
    return None


def check_tunnel_link(link):
    """The reason why a link is refused. An empty field means no tunnel."""
    if not link.strip():
        return None
    result = tunnel_command('check', '-', link=link.strip())
    return (tunnel_error(result) or 'The link is not valid.') if result.returncode else None


def start_live_tunnel(link):
    """Turn on the kill switch and the tunnel in the live system; returns what went wrong."""
    started = tunnel_command('set', '-', link=link)
    # It can fail before its rules are loaded.
    TUNNEL['direct'] = goes_direct(tunnel_command('status'))
    if started.returncode:
        problem = 'The tunnel did not start: ' + tunnel_error(started)
        state = TUNNEL_DIRECT if TUNNEL['direct'] else 'The kill switch still blocks everything outside the tunnel.'
        return problem if state in problem else f'{problem}\n{state}'
    if tunnel_command('test', '--wait', '45').returncode:
        return ('No connection through the tunnel. Everything else stays blocked.\n'
                'Check the server and enter the link again, or restart the computer to install without a tunnel.')
    return None


async def select_tunnel(preset):
    header = TUNNEL_HEADER if not TUNNEL['summary'] else TUNNEL_DIRECT_HEADER if TUNNEL['direct'] else TUNNEL_ON_HEADER
    result = await Input(header=header, placeholder='vless://', password=True, allow_skip=True,
                         validator_callback=check_tunnel_link).show()
    link = result.get_value().strip() if result.type_ == ResultType.Selection and result.has_data() else ''
    if not link:
        return preset
    # From here the live system is behind the kill switch, whether or not the tunnel connects; only if the rules
    # could not be loaded, it is not.
    TUNNEL.update(link=link, summary=tunnel_command('check', '-', link=link).stdout.strip(), connected=False)
    outcome = await Loading(header='Starting the tunnel', data_callback=lambda: {'problem': start_live_tunnel(link)}).show()
    problem = outcome.get_value()['problem']
    TUNNEL['connected'] = problem is None
    if problem:
        await Notify(problem).show()
    return TUNNEL['summary']


def preview_tunnel(item):
    """The inspector next to the main menu, in the form the other settings have."""
    if not TUNNEL['summary']:
        return 'value\noff'
    state = ('on' if TUNNEL['connected'] else 'NOT on here, traffic goes out directly' if TUNNEL['direct'] else
             'no connection, everything is blocked')
    return '\n\n'.join([f'value\n{state}\n{TUNNEL["summary"].split()[0]}', 'files\n' + '\n'.join(TUNNEL_FILES),
                        'packages\narche-tunnel\nxray', 'services\narche-kill-switch\narche-tunnel'])


def tunnel_summary(config):
    if not TUNNEL['summary']:
        return 'Tunnel: off'
    from archinstall.lib.models.network import NicType

    manual = config.network_config and config.network_config.type == NicType.MANUAL
    direct = '. NOT on in this live system: traffic goes out directly' if TUNNEL['direct'] else ''
    return f'Tunnel: {TUNNEL["summary"]}{direct}' + ('. Wired and Wi-Fi use DHCP, not the manual addresses.' if manual else '')


def normalize_tools(tools):
    if not isinstance(tools, list) or not all(isinstance(name, str) for name in tools):
        raise ValueError('Invalid archelinux software selection')
    aliases = {'bun-bin': 'bun', 'basedpyright-bin': 'basedpyright', 'alacritty': 'foot'}
    return list(dict.fromkeys(aliases.get(name, name) for name in tools))


def validate_tools(tools):
    if not isinstance(tools, list) or any(name not in TOOLS for name in tools):
        raise ValueError('Invalid archelinux software selection')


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
        return 'archelinux needs one XFS, Btrfs or ext4 root filesystem mounted at /.'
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
    """Sway gets the tuigreet login unless the profile names another greeter."""
    return swayx_selected(config) and not config.profile_config.greeter


def package_plan(config):
    validate_tools(config.arche_tools)
    tools = ['flatpak' if name in FLATHUB_APPS else name for name in config.arche_tools]
    packages = [*ALWAYS_INSTALLED, *SHELLS[chosen_shell(config)][2], *tools]
    swayx = swayx_selected(config)
    if swayx:
        packages.extend(SWAYX_PACKAGES)
    if snapper_snapshots(config):
        # Snapshot before and after every pacman transaction, not only hourly.
        packages.append('snap-pac')
    if themed_splash(config) or uses_grub(config):
        packages.append('arche-boot-theme')
    if uses_grub(config):
        packages.append('grub')
    if login_screen(config):
        packages.append('arche-greeter')
    if swayx or 'arche-tui-stack' in packages + config.packages:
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
    if TUNNEL['summary']:
        packages.append('arche-tunnel')
    return list(dict.fromkeys(packages))


def prepare_channel():
    subprocess.run(['arche-enable-rolling'], check=True)


def _styled(code, text):
    """Text in one of the 16 colours the Linux console shows exactly, plain off a terminal."""
    return f'\033[{code}m{text}\033[0m' if sys.stdout.isatty() else text


def install_banner(log_path):
    """Open the console phase of the installation with the installer's top line."""
    width = min(shutil.get_terminal_size((80, 25)).columns, 160)
    if sys.stdout.isatty():
        print('\033[2J\033[H', end='')
    rule = '\u2500' if sys.stdout.isatty() else '-'
    # From here on, command output and informational lines go to the log file only.
    logger.quiet = True
    print('\n'.join([_styled('97', 'archelinux') + _styled('90', '  /  ') + _styled('37', 'install'),
                     _styled('90', rule * (width - 1)),
                     _styled('90', 'log ') + _styled('37', str(log_path))]), flush=True)


def stage_text(verb, detail=''):
    """The text of a stage line: the action in bright white, then what it acts on."""
    return '\n' + _styled('1;97', f'{verb:<12}') + ('  ' + _styled('37', detail) if detail else '')


def stage(verb, detail=''):
    """One line for what the installation is doing now, like a build tool."""
    print(stage_text(verb, detail), flush=True)


def install_result(elapsed):
    minutes, seconds = divmod(int(elapsed), 60)
    stage('Installed', f'in {minutes}m {seconds:02d}s')


def finish_message(target):
    """The next command, once the installer exits after a successful installation."""
    print(_styled('1;97', f'{"Next":<12}') + '  ' + _styled('37', 'reboot'))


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
        # Entries read "archelinux", not "archelinux Linux"; the package hook keeps this after grub updates.
        installation.arch_chroot('/usr/lib/arche/arche-grub-name')


def skip_swayx_skel(skel):
    """A copytree ignore function that leaves out the Sway session files."""
    def ignore(directory, names):
        relative = Path(directory).relative_to(skel)
        return {name for name in names if (relative / name).as_posix() in SWAYX_SKEL}
    return ignore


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
    skel = target / 'usr/share/arche/skel'
    shutil.copytree(skel, target / 'etc/skel', dirs_exist_ok=True,
                    ignore=None if swayx_selected(config) else skip_swayx_skel(skel))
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
    # Bluetooth advertises the device to anyone nearby; with a tunnel it stays
    # off until the user turns it on.
    if 'bluez' in packages and not TUNNEL['summary']:
        installation.enable_service('bluetooth.service')
    if TUNNEL['summary']:
        configure_tunnel(target)


def configure_tunnel(target):
    """Write the tunnel and kill switch into the target so its first boot is tunneled."""
    stage('Configuring', 'tunnel')
    # The link goes through standard input: never on a command line, in the
    # archinstall log or in the saved configuration.
    if TUNNEL['link']:
        command, link = ['arch-chroot', str(target), 'arche-tunnel', 'set', '--offline', '-'], TUNNEL['link']
    else:
        command, link = ['arche-tunnel', 'set', '--stored', '--root', str(target)], None
    result = subprocess.run(command, input=link, capture_output=True, text=True, check=False)
    if result.returncode:
        # Not its error output: that can name the server, and this message ends up in install.log.
        raise RuntimeError('arche-tunnel could not configure the tunnel on the new system.')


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
