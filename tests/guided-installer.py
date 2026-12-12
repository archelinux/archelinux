"""Run with the staged, patched Arch runtime on PYTHONPATH; no target disks needed."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from archinstall.lib.models.device import DiskLayoutType, EncryptionType, FilesystemType, ModificationStatus
from archinstall.arche import (DESKTOP_NAMES, DESKTOPS, desktop_summary, package_plan, prepare_target,
                               root_layout_error, session_name, setup_network)
from archinstall.lib.models.network import NicType
from archinstall.lib.args import ArchConfig, Arguments
from archinstall.lib.global_menu import GlobalMenu
from archinstall.scripts import guided

config = ArchConfig.from_config({}, Arguments())
assert config.hostname == 'archelinux'
assert config.network_config.type == NicType.ISO
for old_type in ('nm', 'nm_iwd'):
    old = ArchConfig.from_config({'network_config': {'type': old_type}}, Arguments())
    assert old.network_config.type == NicType.ISO
network_modes = [
    ({}, 'copy'),
    ({'type': 'iwd'}, 'fresh'),
    ({'type': 'manual', 'nics': [{'iface': 'enp1s0', 'dhcp': True}]}, 'manual'),
]
for settings, mode in network_modes:
    network = ArchConfig.from_config({'network_config': settings}, Arguments()).network_config
    calls = []
    install = SimpleNamespace(target='/mnt', configure_nic=calls.append)
    with patch('archinstall.arche.subprocess.run') as run:
        setup_network(install, network)
        run.assert_called_once_with(['bash', '/usr/share/arche/install-network', '/mnt', mode], check=True)
    assert [nic.iface for nic in calls] == (['enp1s0'] if mode == 'manual' else [])
assert ArchConfig.from_config({'hostname': 'workstation'}, Arguments()).hostname == 'workstation'
assert {'bat', 'tmux', 'neovim'} <= set(config.arche_tools) and config.arche_desktop == 'arche-swayfx'
assert 'arche-swayfx' in package_plan(config) and 'arche-swayfx' not in config.arche_tools
assert set(config.kernels) == {'linux-zen', 'linux-lts'}
assert {'foot', 'swaylock', 'fuzzel', 'arche-zsh', 'grim', 'slurp', 'wl-clipboard', 'wiremix', 'bluez', 'bluez-utils', 'android-tools',
        'android-udev', 'libmtp', 'fastfetch', 'go', 'gopls'} <= set(package_plan(config))
assert 'cuda' not in package_plan(config)
assert 'github-cli' not in package_plan(config)
bundles = {'arche-base', 'arche-tui-stack', 'arche-agentic-core', 'arche-cuda'}
assert bundles.isdisjoint(package_plan(config))
for bundle in bundles:
    choice = ArchConfig.from_config({'arche_tools': [bundle], 'kernels': ['linux']}, Arguments())
    plan = package_plan(ArchConfig.from_config(choice.safe_config(), Arguments()))
    assert set(plan) & bundles == {bundle}
    assert ('linux-headers' in plan) == (bundle == 'arche-cuda')
legacy = ArchConfig.from_config({'arche_tools': ['bun-bin', 'basedpyright-bin']}, Arguments())
assert legacy.arche_tools == ['bun', 'basedpyright']
legacy_terminals = ArchConfig.from_config({'arche_tools': ['alacritty', 'foot']}, Arguments())
assert legacy_terminals.arche_tools == ['foot']
assert 'foot' in package_plan(legacy_terminals) and 'alacritty' not in package_plan(legacy_terminals)
config.arche_tools = ['github-cli']
assert 'github-cli' in package_plan(config)
assert ArchConfig.from_config(config.safe_config(), Arguments()).arche_tools == ['github-cli']
# Configurations from 2.0 listed the desktop among the tools.
for selection in (['arche-swayfx'], ['sway', 'arche-swayfx']):
    legacy_desktop = ArchConfig.from_config({'arche_tools': selection}, Arguments())
    assert legacy_desktop.arche_desktop == 'arche-swayfx' and legacy_desktop.arche_tools == []
    plan = package_plan(legacy_desktop)
    assert {'arche-swayfx', 'foot', 'grim', 'waybar'} <= set(plan) and 'sway' not in plan
assert ArchConfig.from_config({'arche_tools': ['sway', 'bat']}, Arguments()).arche_desktop == 'sway'
assert ArchConfig.from_config({'arche_tools': ['bat']}, Arguments()).arche_desktop == 'none'
for desktop, session, portal in (('arche-swayfx', 'sway', 'xdg-desktop-portal-wlr'), ('sway', 'sway', 'xdg-desktop-portal-wlr'),
                                 ('niri', 'niri', 'xdg-desktop-portal-gnome'), ('hyprland', 'hyprland', 'xdg-desktop-portal-hyprland')):
    chosen = ArchConfig.from_config({'arche_desktop': desktop, 'arche_tools': ['bat']}, Arguments())
    assert ArchConfig.from_config(chosen.safe_config(), Arguments()).arche_desktop == desktop
    plan = package_plan(chosen)
    assert {desktop, portal, 'arche-greeter', 'waybar', 'foot', 'fuzzel', 'swaylock', 'wiremix'} <= set(plan), plan
    assert not (set(DESKTOPS) - {desktop}) & set(plan)
    assert session_name(chosen) == session and DESKTOP_NAMES[desktop] in desktop_summary(chosen)
    with TemporaryDirectory() as directory, patch('archinstall.arche.shutil.copytree'), patch('archinstall.arche.shutil.copyfile'):
        installation = Mock(target=Path(directory), _kernel_params=[])
        prepare_target(installation, chosen)
        assert (Path(directory) / 'etc/arche/session').read_text() == session + '\n'
        installation.enable_service.assert_any_call('greetd.service')
console = ArchConfig.from_config({'arche_desktop': 'none'}, Arguments())
assert 'tmux' in console.arche_tools and session_name(console) is None
assert not {'arche-greeter', 'waybar', 'foot', 'swaylock'} & set(package_plan(console))
assert 'text console' in desktop_summary(console)
with TemporaryDirectory() as directory, patch('archinstall.arche.shutil.copytree'), patch('archinstall.arche.shutil.copyfile'):
    installation = Mock(target=Path(directory), _kernel_params=[])
    prepare_target(installation, console)
    assert not (Path(directory) / 'etc/arche/session').exists()
    assert call('greetd.service') not in installation.enable_service.call_args_list
# The full terminal bundle brings Sway with it, so it still gets the login screen.
bundle = ArchConfig.from_config({'arche_desktop': 'none', 'arche_tools': ['arche-tui-stack']}, Arguments())
assert session_name(bundle) == 'sway' and 'arche-greeter' in package_plan(bundle)
config.arche_desktop = 'none'
assert ArchConfig.from_config({}, Arguments()).arche_shell == 'zsh'
for shell, path, package in (('zsh', '/bin/zsh', 'arche-zsh'), ('zsh-plain', '/bin/zsh', 'zsh-completions'),
                             ('bash', '/bin/bash', 'bash-completion'), ('fish', '/usr/bin/fish', 'fish')):
    chosen = ArchConfig.from_config({'arche_shell': shell, 'arche_tools': []}, Arguments())
    assert ArchConfig.from_config(chosen.safe_config(), Arguments()).arche_shell == shell
    plan = package_plan(chosen)
    assert package in plan and ('arche-zsh' in plan) == (shell == 'zsh'), (shell, plan)
    with TemporaryDirectory() as directory, patch('archinstall.arche.shutil.copytree'), \
            patch('archinstall.arche.shutil.copyfile') as copy:
        target = Path(directory)
        installation = Mock(target=target, _kernel_params=[])
        prepare_target(installation, chosen)
        installation.arch_chroot.assert_any_call('useradd -D -s ' + path)
        omz = call(target / 'usr/share/arche/zshrc', target / 'etc/skel/.zshrc')
        assert (omz in copy.call_args_list) == (shell == 'zsh')
        fish = target / 'etc/skel/.config/fish/config.fish'
        assert fish.exists() == (shell == 'fish')
        if shutil.which('fish') and fish.exists():
            subprocess.run(['fish', '--no-execute', str(fish)], check=True)
workflow_tools = {'worktrunk', 'herdr', 'lazyagents', 'difftastic', 'playwright', 'openspec', 'beads', 'ccusage'}
optional_tools = {'paru', 'yazi', 'btop', 'arche-waybar-github', 'firefox', 'arche-agent-desktop'} | workflow_tools
assert optional_tools.isdisjoint(package_plan(ArchConfig.from_config({}, Arguments())))
for name in sorted(optional_tools):
    config.arche_tools = [name]
    restored = ArchConfig.from_config(config.safe_config(), Arguments())
    assert set(package_plan(restored)) & optional_tools == {name}
    assert 'grim' not in package_plan(restored)
    assert ('udisks2' in package_plan(restored)) == (name == 'yazi')
assert 'udisks2' not in package_plan(ArchConfig.from_config({}, Arguments()))
config = ArchConfig.from_config({'arche_tools': sorted(workflow_tools)}, Arguments())
assert set(package_plan(config)) & optional_tools == workflow_tools
assert {'sway', 'chromium', 'ollama', 'llama.cpp'}.isdisjoint(package_plan(config))
additional_yazi = ArchConfig.from_config({'arche_tools': [], 'packages': ['yazi']}, Arguments())
assert 'udisks2' in package_plan(additional_yazi)
for selected in ([], ['spotify'], ['spotify-player'], ['spotify', 'spotify-player'],
                 ['google-chrome'], ['google-chrome', 'spotify', 'firefox']):
    config.arche_tools = selected
    restored = ArchConfig.from_config(config.safe_config(), Arguments())
    assert restored.arche_tools == selected
    plan = package_plan(restored)
    assert {'spotify', 'google-chrome', 'chromium'}.isdisjoint(plan)
    assert ('flatpak' in plan) == bool({'spotify', 'google-chrome'} & set(selected))
    assert ('firefox' in plan) == ('firefox' in selected)
    assert ('spotify-player' in plan) == ('spotify-player' in selected)
with TemporaryDirectory() as target, patch('archinstall.arche.shutil.copytree'), patch('archinstall.arche.shutil.copyfile'):
    installation = Mock(target=Path(target), _kernel_params=[])
    prepared = ArchConfig.from_config({'arche_tools': ['google-chrome', 'spotify', 'sway']}, Arguments())
    prepare_target(installation, prepared)
    assert (Path(target) / 'etc/arche/session').read_text() == 'sway\n'
    assert installation.arch_chroot.call_args_list[1:3] == [
        call('flatpak remote-add --system --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo'),
        call('flatpak install --system --noninteractive flathub com.google.Chrome com.spotify.Client', peek_output=True),
    ]
    installation.enable_service.assert_any_call('bluetooth.service')
    installation.enable_service.assert_any_call('greetd.service')
for tools, additional, desktop_id in (
    ([], [], None),
    (['firefox'], [], 'firefox.desktop'),
    ([], ['firefox'], 'firefox.desktop'),
    (['google-chrome', 'firefox'], [], 'com.google.Chrome.desktop'),
    (['firefox', 'google-chrome'], [], 'firefox.desktop'),
):
    prepared = ArchConfig.from_config({'arche_tools': tools, 'packages': additional}, Arguments())
    assert ('xdg-utils' in package_plan(prepared)) == bool(desktop_id)
    with TemporaryDirectory() as directory, patch('archinstall.arche.shutil.copytree'), patch('archinstall.arche.shutil.copyfile'):
        target = Path(directory)
        prepare_target(Mock(target=target, _kernel_params=[]), prepared)
        profile = target / 'etc/profile.d/arche-browser.sh'
        associations = target / 'etc/xdg/mimeapps.list'
        launcher = target / 'usr/local/bin/arche-chrome'
        if desktop_id is None:
            assert not profile.exists() and not associations.exists() and not launcher.exists()
            continue
        command = '/usr/local/bin/arche-chrome' if desktop_id == 'com.google.Chrome.desktop' else 'firefox'
        assert profile.read_text() == f'export BROWSER="${{BROWSER:-{command}}}"\n'
        for mime_type in ('x-scheme-handler/http', 'x-scheme-handler/https', 'text/html'):
            assert f'{mime_type}={desktop_id};' in associations.read_text().splitlines()
        if desktop_id == 'com.google.Chrome.desktop':
            assert launcher.stat().st_mode & 0o111
            assert 'exec /usr/bin/flatpak run com.google.Chrome "$@"' in launcher.read_text()
        else:
            assert not launcher.exists()
config.arche_tools = ['neovim']
assert {'git', 'unzip', 'gcc', 'tree-sitter-cli', 'fd', 'ripgrep', 'arche-neovim-parsers'} <= set(package_plan(config))
# Cancel the first interactive screen. No configuration is written and no disk is touched.
with patch.object(guided.tui, 'run', return_value=None) as render:
    try:
        guided.main(SimpleNamespace(config=config, args=Arguments()))
    except SystemExit as stop:
        assert stop.code == 0
    render.assert_called_once()
    menu = render.call_args.args[0]
    assert isinstance(menu, GlobalMenu) and menu._title == 'archelinux'
for key in ('arche_desktop', 'arche_tools', 'disk_config', 'kernels', 'packages'):
    assert menu._item_group.find_by_key(key).action is not None
assert 'profile_config' not in [item.key for item in menu._item_group.items]
config = ArchConfig.from_config({'arche_tools': [], 'kernels': ['linux']}, Arguments())
assert set(package_plan(config)) == {
    'arche-workspace-defaults', 'arche-maintenance', 'arche-zsh', 'fastfetch', 'iwd',
    'android-tools', 'android-udev', 'libmtp', 'arche-boot-theme', 'grub',
}
assert ArchConfig.from_config(config.safe_config(), Arguments()).arche_tools == []
config.arche_tools = ['bat', 'nvidia-open-dkms', 'ollama']
assert {'bat', 'linux-headers', 'arche-inference-defaults'} <= set(package_plan(config))
assert not {'sway', 'tmux', 'linux-lts-headers', 'cuda'} & set(package_plan(config))
for invalid in ({'arche_shell': 'tcsh'}, {'arche_tools': ['missing-package']}, {'arche_desktop': 'gnome'}):
    try:
        ArchConfig.from_config(invalid, Arguments())
    except ValueError:
        continue
    raise AssertionError(invalid)
layout = SimpleNamespace(config_type=DiskLayoutType.Default, lvm_config=None, device_modifications=[])
assert root_layout_error(layout)
part = SimpleNamespace(status=ModificationStatus.CREATE, fs_type=FilesystemType.XFS, is_root=lambda: True)
layout.device_modifications = [SimpleNamespace(partitions=[part])]
assert root_layout_error(layout) is None
for allowed in (FilesystemType.BTRFS, FilesystemType.EXT4):
    part.fs_type = allowed
    assert root_layout_error(layout) is None
part.fs_type = FilesystemType.F2FS
assert root_layout_error(layout)
part.fs_type = FilesystemType.XFS
from archinstall.lib.disk.default_layouts import select_main_filesystem_format
from archinstall.lib.disk.disk_menu import DiskLayoutConfigurationMenu
from archinstall.lib.models.device import SnapshotType
assert select_main_filesystem_format is not None
assert DiskLayoutConfigurationMenu(None)._disk_menu_config.btrfs_snapshot_config.snapshot_type == SnapshotType.Snapper
from archinstall.arche import snapper_snapshots
from archinstall.lib.models.device import BtrfsOptions, SnapshotConfig
def btrfs_layout(default_vols, snapshot):
    return SimpleNamespace(has_default_btrfs_vols=lambda: default_vols,
                           btrfs_options=BtrfsOptions(snapshot_config=SnapshotConfig(snapshot) if snapshot else None))
snap = ArchConfig.from_config({'arche_tools': []}, Arguments())
for default_vols, snapshot, expected in ((True, SnapshotType.Snapper, True), (True, SnapshotType.Timeshift, False),
                                         (True, None, False), (False, SnapshotType.Snapper, False)):
    snap.disk_config = btrfs_layout(default_vols, snapshot)
    assert snapper_snapshots(snap) == expected
    assert ('snap-pac' in package_plan(snap)) == expected
snap.disk_config = None
assert 'snap-pac' not in package_plan(snap)
print('Arche menus, defaults, XFS validation, saved configs and package plans passed')

# The final interactive review distinguishes whole-disk erase from partition changes.
from archinstall.arche import installation_review

size = SimpleNamespace(format_highest=lambda: '16 GiB')
part = SimpleNamespace(dev_path='/dev/example2', status=ModificationStatus.MODIFY,
                       length=size, fs_type=FilesystemType.XFS, mountpoint='/')
drive = SimpleNamespace(device_path='/dev/example', wipe=False, partitions=[part])
config.disk_config = SimpleNamespace(config_type=DiskLayoutType.Manual, lvm_config=None, has_default_btrfs_vols=lambda: False,
                                     disk_encryption=None, device_modifications=[drive])
review = installation_review(config)
for value in ('Use existing partition table', '/dev/example2', 'Reformat', 'xfs',
              'encryption is off', 'bat', 'linux', 'Oh My Zsh'):
    assert value in review, value
drive.wipe = True
assert 'Erase partition table' in installation_review(config)
config.disk_config.disk_encryption = SimpleNamespace(
    encryption_type=EncryptionType.LUKS, summary=lambda _: ['LUKS'], partitions=[part], lvm_volumes=[],
)
review = installation_review(config)
assert 'Encrypt /' in review and 'encryption is off' not in review
config.disk_config = SimpleNamespace(config_type=DiskLayoutType.Pre_mount, mountpoint='/mnt', has_default_btrfs_vols=lambda: False)
review = installation_review(config)
assert '/mnt' in review and 'Erase partition table' not in review
print('Direct menu entry, title and final disk review passed')

# Boot chain: themed GRUB, the archelinux splash, quiet kernel output and the login screen.
from archinstall.arche import GRUB_SETTINGS, QUIET_BOOT, configure_boot, set_shell_variables
from archinstall.lib.models.bootloader import Bootloader, BootloaderConfiguration, PlymouthTheme

config = ArchConfig.from_config({}, Arguments())
assert config.bootloader_config.bootloader == Bootloader.Grub
assert config.bootloader_config.plymouth == PlymouthTheme.ARCHE and not config.bootloader_config.uki
for uefi in (True, False):
    default = BootloaderConfiguration.get_default(uefi)
    assert default.bootloader == Bootloader.Grub and default.plymouth == PlymouthTheme.ARCHE
assert BootloaderConfiguration.get_default(True, skip_boot=True).bootloader == Bootloader.NO_BOOTLOADER
plan = package_plan(config)
assert {'arche-boot-theme', 'grub', 'arche-greeter'} <= set(plan)
assert 'arche-greeter' not in package_plan(ArchConfig.from_config({'arche_tools': ['bat']}, Arguments()))
assert 'arche-greeter' in package_plan(ArchConfig.from_config({'arche_tools': ['arche-tui-stack']}, Arguments()))
plain = ArchConfig.from_config({'bootloader_config': {'bootloader': 'Systemd-boot', 'uki': False, 'removable': False}}, Arguments())
assert plain.bootloader_config.plymouth is None
assert {'arche-boot-theme', 'grub'}.isdisjoint(package_plan(plain))
splash_only = ArchConfig.from_config({'bootloader_config': {'bootloader': 'Limine', 'uki': False, 'removable': True,
                                                            'plymouth': 'arche'}}, Arguments())
assert 'arche-boot-theme' in package_plan(splash_only) and 'grub' not in package_plan(splash_only)
reviewed = ArchConfig.from_config({}, Arguments())
reviewed.disk_config = SimpleNamespace(config_type=DiskLayoutType.Pre_mount, mountpoint='/mnt', has_default_btrfs_vols=lambda: False)
assert 'Boot: Grub with the archelinux menu theme, archelinux splash, tuigreet login screen.' in installation_review(reviewed)
plain.disk_config = reviewed.disk_config
assert 'Boot: Systemd-boot, text boot messages, tuigreet login screen.' in installation_review(plain)

stock_grub = '''GRUB_DEFAULT=0
GRUB_TIMEOUT=5
GRUB_DISTRIBUTOR="Arch"
GRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet"
GRUB_GFXMODE=auto
# Uncomment one of them for the gfx desired, a image background or a gfxtheme
#GRUB_BACKGROUND="/path/to/wallpaper"
#GRUB_THEME="/path/to/gfxtheme"
GRUB_TIMEOUT=7
'''
with TemporaryDirectory() as directory:
    target = Path(directory)
    (target / 'etc/default').mkdir(parents=True)
    (target / 'etc/default/grub').write_text(stock_grub)
    theme = target / 'usr/share/grub/themes/arche'
    theme.mkdir(parents=True)
    (theme / 'theme.txt').write_text('title-text: ""\n')
    installation = Mock(target=target, _kernel_params=['quiet'])
    configure_boot(installation, config)
    assert installation._kernel_params == ['quiet', *QUIET_BOOT]
    configure_boot(installation, config)
    assert installation._kernel_params == ['quiet', *QUIET_BOOT]
    assert (target / 'boot/grub/themes/arche/theme.txt').exists()
    written = (target / 'etc/default/grub').read_text().splitlines()
    for key, value in GRUB_SETTINGS.items():
        assert written.count(f'{key}={value}') == 1, key
    assert not any(line.startswith('GRUB_TIMEOUT=') and line != 'GRUB_TIMEOUT=3' for line in written)
    assert 'GRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet"' in written
    assert '#GRUB_BACKGROUND="/path/to/wallpaper"' in written
    plain_target = Mock(target=target / 'plain', _kernel_params=[])
    configure_boot(plain_target, plain)
    assert plain_target._kernel_params == QUIET_BOOT and not (target / 'plain/boot').exists()
with TemporaryDirectory() as directory:
    fresh = Path(directory) / 'grub'
    set_shell_variables(fresh, {'GRUB_TIMEOUT': '3'})
    assert fresh.read_text() == 'GRUB_TIMEOUT=3\n'
print('Boot theme, splash, quiet boot, GRUB settings and login screen passed')
