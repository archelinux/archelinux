"""Run with the staged, patched Arch runtime on PYTHONPATH; no target disks needed."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from archinstall.lib.models.device import DiskLayoutType, EncryptionType, FilesystemType, ModificationStatus
from archinstall.arche import (SWAYX, SWAYX_PACKAGES, SWAYX_SKEL, login_screen, package_plan, prepare_target,
                               root_layout_error, setup_network, skip_swayx_skel, swayx_profile_config, swayx_selected)
from archinstall.lib.profile.profile_menu import ProfileMenu
from archinstall.lib.profile.profiles_handler import profile_handler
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
# archelinux's Sway is an archinstall desktop profile, selected by default.
assert {'bat', 'tmux', 'neovim'} <= set(config.arche_tools) and swayx_selected(config)
assert config.profile_config.profile.name == 'Desktop'
assert config.profile_config.profile.current_selection_names() == [SWAYX]
assert config.profile_config.gfx_driver.value == 'All open-source' and config.profile_config.greeter is None
assert swayx_selected(ArchConfig.from_config(config.safe_config(), Arguments()))
desktops = [profile.name for profile in profile_handler.get_desktop_profiles()]
assert SWAYX == 'Sway' and {SWAYX, 'GNOME', 'KDE Plasma', 'Xfce4', 'Cinnamon', 'Cosmic', 'Hyprland', 'niri', 'i3-wm'} <= set(desktops)
# One Sway entry, ours: the stock Sway profile is never loaded and nothing is called SwayX.
assert desktops.count('Sway') == 1 and 'SwayX' not in desktops, desktops
swayx = profile_handler.get_profile_by_name(SWAYX)
assert type(swayx).__name__ == 'SwayXProfile'
assert 'SwayX' not in swayx.preview_text() and 'Arche' not in swayx.preview_text()
assert swayx.packages == SWAYX_PACKAGES and swayx.default_greeter_type is None and swayx.is_graphic_driver_supported()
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
# The desktop list puts Sway first and preselects it.
import asyncio
from archinstall.tui.result import ResultType

class ShownSelection:
    groups = []
    def __class_getitem__(cls, _):
        return cls
    def __init__(self, group, **_):
        self.groups.append(group)
    async def show(self):
        return SimpleNamespace(type_=ResultType.Skip)

desktop_profile = profile_handler.get_profile_by_name('Desktop')
with patch.dict(desktop_profile.do_on_select.__globals__, {'Selection': ShownSelection}):
    for preset in ([], [profile_handler.get_profile_by_name('GNOME')]):
        desktop_profile.current_selection = preset
        asyncio.run(desktop_profile.do_on_select())
        group = ShownSelection.groups[-1]
        names = [item.value.name for item in group.items]
        assert names[0] == SWAYX and names[1:] == sorted(names[1:], key=str.lower), names
        assert [item.value.name for item in group.selected_items] == ([p.name for p in preset] or [SWAYX])
# Sway alone always logs in through tuigreet, so its greeter submenu is off.
assert not ProfileMenu(swayx_profile_config())._item_group.find_by_key('greeter').enabled

def stock(details, greeter, tools=None):
    settings = {'profile_config': {'profile': {'main': 'Desktop', 'details': details},
                                   'gfx_driver': 'All open-source', 'greeter': greeter}}
    if tools is not None:
        settings['arche_tools'] = tools
    return ArchConfig.from_config(settings, Arguments())

# Every other profile installs exactly as stock archinstall: its packages and greeter, no Arche desktop files.
gnome = stock(['GNOME'], 'gdm', ['bat'])
assert gnome.profile_config.profile.current_selection_names() == ['GNOME'] and gnome.profile_config.greeter.value == 'gdm'
assert not swayx_selected(gnome) and not login_screen(gnome)
assert ProfileMenu(gnome.profile_config)._item_group.find_by_key('greeter').enabled
assert not {'arche-greeter', 'arche-swayfx', 'waybar', 'foot', 'fuzzel', 'mako', 'wiremix', 'bluez'} & set(package_plan(gnome))
installation = Mock()
profile_handler.install_profile_config(installation, gnome.profile_config)
added = {name for entry in installation.add_additional_packages.call_args_list for name in entry.args[0]}
assert {'gnome', 'gdm', 'mesa'} <= added and not set(SWAYX_PACKAGES) & added, added
installation.enable_service.assert_any_call(['gdm'])
for profile_name, greeter in (('KDE Plasma', 'plasma-login-manager'), ('Hyprland', 'sddm'), ('niri', 'ly')):
    chosen = stock([profile_name], greeter)
    assert not swayx_selected(chosen) and 'arche-swayfx' not in package_plan(chosen)
    assert ArchConfig.from_config(chosen.safe_config(), Arguments()).profile_config.profile.current_selection_names() == [profile_name]
# Profiles are shared objects, so build each configuration right before using it.
for make in (lambda: stock(['GNOME'], 'gdm'), lambda: stock(['niri'], 'ly'),
             lambda: ArchConfig.from_config({}, Arguments())):
    chosen = make()
    with TemporaryDirectory() as directory, patch('archinstall.arche.shutil.copytree') as copytree, \
            patch('archinstall.arche.shutil.copyfile'):
        installation = Mock(target=Path(directory), _kernel_params=[])
        prepare_target(installation, chosen)
        assert (copytree.call_args.kwargs['ignore'] is None) == swayx_selected(chosen)
        assert (call('greetd.service') in installation.enable_service.call_args_list) == swayx_selected(chosen)
        assert not (Path(directory) / 'etc/arche/session').exists()
# Stock desktops get the terminal, editor and shell files but none of the Sway session.
with TemporaryDirectory() as directory:
    skel = Path(directory) / 'skel'
    for name in (*SWAYX_SKEL, '.config/nvim/init.lua', '.config/yazi/theme.toml', '.bashrc'):
        (skel / name).parent.mkdir(parents=True, exist_ok=True)
        (skel / name).write_text(name)
    shutil.copytree(skel, Path(directory) / 'stock', ignore=skip_swayx_skel(skel))
    copied = {str(path.relative_to(Path(directory) / 'stock')) for path in (Path(directory) / 'stock').rglob('*') if path.is_file()}
    assert copied == {'.config/nvim/init.lua', '.config/yazi/theme.toml', '.bashrc'}, copied
# Sway next to another desktop uses that desktop's greeter.
mixed = stock([SWAYX, 'GNOME'], 'gdm')
assert swayx_selected(mixed) and not login_screen(mixed) and 'arche-greeter' not in package_plan(mixed)
# Configurations naming stock Sway or the old SwayX get archelinux's Sway, once, without stock seat access.
for details in (['Sway'], ['SwayX'], ['SwayX', 'Sway']):
    settings = {'profile_config': {'profile': {'main': 'Desktop', 'details': details,
                                               'custom_settings': {name: {'seat_access': 'seatd'} for name in details}},
                                   'gfx_driver': 'All open-source', 'greeter': None}}
    chosen = ArchConfig.from_config(settings, Arguments())
    selection = chosen.profile_config.profile.current_selection
    assert [p.name for p in selection] == [SWAYX] and selection[0] is swayx and swayx.custom_settings == {}, details
    assert swayx_selected(chosen) and login_screen(chosen) and 'seatd' not in package_plan(chosen)
    assert {'arche-swayfx', 'arche-greeter'} <= set(package_plan(chosen)) and 'sway' not in package_plan(chosen)
    saved = chosen.safe_config()['profile_config']['profile']
    assert saved['details'] == [SWAYX], saved
# A plain upstream configuration, with no Arche keys, behaves as in stock archinstall.
plasma = ArchConfig.from_config({'profile_config': {'profile': {'main': 'Desktop', 'details': ['KDE Plasma']},
                                                    'gfx_driver': 'Intel (open-source)', 'greeter': 'sddm'}}, Arguments())
assert plasma.profile_config.gfx_driver.value == 'Intel (open-source)' and plasma.profile_config.greeter.value == 'sddm'
assert plasma.profile_config.profile.current_selection_names() == ['KDE Plasma'] and not swayx_selected(plasma)
# Configurations from 2.0 listed the desktop among the tools; those map to archelinux's Sway.
for selection, tools in ((['arche-swayfx'], []), (['sway', 'arche-swayfx'], []), (['sway', 'bat'], ['bat']),
                         (['arche-tui-stack'], ['arche-tui-stack'])):
    legacy_desktop = ArchConfig.from_config({'arche_tools': selection}, Arguments())
    assert swayx_selected(legacy_desktop) and legacy_desktop.arche_tools == tools, selection
    plan = package_plan(legacy_desktop)
    assert {'arche-swayfx', 'arche-greeter', 'foot', 'grim', 'waybar'} <= set(plan) and 'sway' not in plan
legacy_gnome = stock(['GNOME', 'Sway'], 'gdm', ['sway'])
assert legacy_gnome.profile_config.profile.current_selection_names() == ['GNOME', SWAYX]
legacy_gnome = stock(['GNOME'], 'gdm', ['sway'])
assert legacy_gnome.profile_config.profile.current_selection_names() == [SWAYX, 'GNOME']
assert swayx_selected(stock([], None, ['arche-swayfx']))
legacy_console = ArchConfig.from_config({'arche_tools': ['bat']}, Arguments())
assert legacy_console.profile_config is None and not swayx_selected(legacy_console)
# Console only: no profile, as upstream. Saved, it stays a console system.
for console in (ArchConfig.from_config({'profile_config': None}, Arguments()),
                ArchConfig.from_config({'profile_config': {'profile': {'main': 'Minimal'}, 'gfx_driver': None, 'greeter': None}}, Arguments())):
    assert 'tmux' in console.arche_tools and not swayx_selected(console) and not login_screen(console)
    assert not {'arche-greeter', 'waybar', 'foot', 'swaylock', 'wiremix'} & set(package_plan(console))
    with TemporaryDirectory() as directory, patch('archinstall.arche.shutil.copytree'), patch('archinstall.arche.shutil.copyfile'):
        installation = Mock(target=Path(directory), _kernel_params=[])
        prepare_target(installation, console)
        assert call('greetd.service') not in installation.enable_service.call_args_list
console = ArchConfig.from_config({'profile_config': None, 'arche_tools': ['arche-tui-stack']}, Arguments())
assert console.safe_config()['profile_config'] is None
assert ArchConfig.from_config(console.safe_config(), Arguments()).profile_config is None
config.profile_config = None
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
    calls = installation.arch_chroot.call_args_list
    remote = call('flatpak remote-add --system --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo')
    assert calls[calls.index(remote):calls.index(remote) + 2] == [
        remote,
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
for key in ('profile_config', 'arche_shell', 'arche_tools', 'disk_config', 'kernels', 'packages'):
    assert menu._item_group.find_by_key(key).action is not None
assert 'arche_desktop' not in [item.key for item in menu._item_group.items]
config = ArchConfig.from_config({'arche_tools': [], 'kernels': ['linux']}, Arguments())
assert set(package_plan(config)) == {
    'arche-workspace-defaults', 'arche-maintenance', 'arche-zsh', 'fastfetch', 'iwd',
    'android-tools', 'android-udev', 'libmtp', 'arche-boot-theme', 'grub',
}
assert ArchConfig.from_config(config.safe_config(), Arguments()).arche_tools == []
config.arche_tools = ['bat', 'nvidia-open-dkms', 'ollama']
assert {'bat', 'linux-headers', 'arche-inference-defaults'} <= set(package_plan(config))
assert not {'sway', 'tmux', 'linux-lts-headers', 'cuda'} & set(package_plan(config))
for invalid in ({'arche_shell': 'tcsh'}, {'arche_tools': ['missing-package']}):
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
              'Encryption: off', 'bat', 'linux', 'Oh My Zsh'):
    assert value in review, value
drive.wipe = True
assert 'Erase partition table' in installation_review(config)
config.disk_config.disk_encryption = SimpleNamespace(
    encryption_type=EncryptionType.LUKS, summary=lambda _: ['LUKS'], partitions=[part], lvm_volumes=[],
)
review = installation_review(config)
assert 'Encrypt /' in review and 'Encryption: off' not in review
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
    installation.arch_chroot.assert_called_with('/usr/lib/arche/arche-grub-name')
    plain_target.arch_chroot.assert_not_called()
with TemporaryDirectory() as directory:
    fresh = Path(directory) / 'grub'
    set_shell_variables(fresh, {'GRUB_TIMEOUT': '3'})
    assert fresh.read_text() == 'GRUB_TIMEOUT=3\n'
print('Boot theme, splash, quiet boot, GRUB settings and login screen passed')

# The installer presents itself as archelinux, in the Litho Dark palette, and fits an 80x25 console.
import asyncio
from archinstall.lib.general.general_menu import PostInstallationAction
from archinstall.lib.mirror.mirror_handler import MirrorListHandler
from archinstall.tui.components import ARCHE_THEME, TApp, WORKBENCH, _AppInstance

assert all('archinstall' not in action.value.lower() for action in PostInstallationAction)
assert not [item.text for item in menu._item_group.items if 'archinstall' in item.text.lower()]
hostname_item = menu._item_group.find_by_key('hostname')
inspected = hostname_item.preview_action(hostname_item)
assert inspected.startswith('value\n') and inspected.endswith('files\n/etc/hostname'), inspected
profile_item = menu._item_group.find_by_key('profile_config')
assert profile_item.preview_action(profile_item) == 'value\nnot set'
from archinstall.default_profiles.desktop import DesktopProfile
from archinstall.lib.models.profile import ProfileConfiguration
from archinstall.lib.profile.profiles_handler import profile_handler
saved_profile = profile_item.value
profile_item.value = ProfileConfiguration(profile=DesktopProfile([profile_handler.get_profile_by_name('Sway')]))
inspected = profile_item.preview_action(profile_item)
profile_item.value = saved_profile
assert inspected.startswith('value\nSway\n') and '\n\npackages\n' in inspected and '\narche-swayfx\n' in inspected, inspected


async def render_main_menu(size):
    shown = GlobalMenu(ArchConfig.from_config({}, Arguments()), MirrorListHandler(offline=True), False, title='archelinux')
    app = TApp.app = _AppInstance(shown)
    async with app.run_test(size=size) as pilot:
        await pilot.pause(0.5)
        assert app.theme == ARCHE_THEME.name and app.current_theme.primary == '#998f9f'
        text = '\n'.join(strip.text for strip in app.screen._compositor.render_strips())
        app.exit(None)
    return text


for size in ((80, 25), (160, 50)):
    screen = asyncio.run(render_main_menu(size))
    lines = screen.splitlines()
    assert lines[0].lstrip().startswith('archelinux') and 'disk none' in lines[0], lines[0]
    assert ' uefi ' in lines[0] or ' bios ' in lines[0], lines[0]
    assert len(lines) == size[1] and 'enter select' in lines[-1] and '? help' in lines[-1], lines
    assert 'Installer language' in screen and 'rchinstall' not in screen and 'minimal, transparent' not in screen
print('Status line, key line and wording passed at 80x25 and 160x50')


async def render_long_input():
    from textual.widgets import Input

    shown = GlobalMenu(ArchConfig.from_config({}, Arguments()), MirrorListHandler(offline=True), False, title='archelinux')
    app = TApp.app = _AppInstance(shown)
    async with app.run_test(size=(80, 25)) as pilot:
        await pilot.pause(0.5)
        await pilot.press('down', 'enter')
        await pilot.pause(0.5)
        app.screen.query_one(Input).value = 'vless://' + 'x' * 220
        await pilot.pause(0.5)
        text = '\n'.join(strip.text for strip in app.screen._compositor.render_strips())
        app.exit(None)
    return text


# A share link is longer than the field: what was typed stays visible, as dots, instead of a scrollbar.
screen = asyncio.run(render_long_input())
assert 'Takes a vless:// link' in screen and '\u2022' * 40 in screen, screen

import io
from contextlib import redirect_stdout
from archinstall.lib import log as arche_log
from archinstall.lib.command import SysCommand
from archinstall.lib.exceptions import SysCallError
from archinstall.lib.menu import util as menu_util

with TemporaryDirectory() as logs:
    saved_path, saved_quiet = arche_log.logger.path, arche_log.logger.quiet
    arche_log.logger.path = Path(logs)
    try:
        screen = io.StringIO()
        with redirect_stdout(screen), patch.object(menu_util.time, 'sleep', lambda _: None):
            assert menu_util.delayed_warning('Partitioning /dev/example in')
            arche_log.logger.quiet = True
            arche_log.info('Installing packages: base')
            SysCommand(['/bin/sh', '-c', 'echo "(1/9) installing base"'], peek_output=True)
            try:
                SysCommand(['/bin/sh', '-c', 'echo "error: target not found: nothing"; exit 1'], peek_output=True)
                raise AssertionError('the failing command did not raise')
            except SysCallError:
                pass
        shown, logged = screen.getvalue(), arche_log.logger.path.read_text()
        assert shown.startswith('Partitioning /dev/example in 5s, ctrl+c to cancel\n'), shown
        assert '5...4' not in shown and '(1/9)' not in shown and 'Installing packages' not in shown, shown
        assert 'error: target not found: nothing' in shown and str(arche_log.logger.path) in shown, shown
        assert '(1/9) installing base' in logged and 'Installing packages: base' in logged, logged
    finally:
        arche_log.logger.path, arche_log.logger.quiet = saved_path, saved_quiet
print('Quiet install output, failure tail and one-line pause passed')

# Tunnel step: the share link stays in memory, reaches arche-tunnel only on
# standard input and never enters the configuration.
import asyncio
from archinstall import arche
from archinstall.tui.result import Result, ResultType

tunnel_item = next(item for item in menu._item_group.items if item.text == 'Tunnel')
assert tunnel_item.key is None and tunnel_item.action is arche.select_tunnel
assert menu._item_group.items.index(tunnel_item) == 1 and 'Tunnel' in [item.text for item in WORKBENCH.sections]
assert arche.TUNNEL == {'link': None, 'summary': None, 'connected': False, 'direct': False} and arche.tunnel_summary(config) == 'Tunnel: off'
assert arche.preview_tunnel(tunnel_item) == tunnel_item.preview_action(tunnel_item) == 'value\noff'
assert 'arche-tunnel' not in package_plan(config)
link = 'vless://0e3f6c8a-1b2c-4d5e-8f90-123456789abc@192.0.2.10:443?security=reality&sni=www.example.com&pbk=' + 'A' * 43 + '&flow=xtls-rprx-vision'
inputs = ['vless://bad', f'  {link}\n']
notices, commands = [], []


def fake_run(command, input=None, **kwargs):
    commands.append((command, input))
    if command[1:] == ['check', '-'] and input != link:
        return subprocess.CompletedProcess(command, 2, '', 'arche-tunnel: the link is not valid.\n')
    if command[1:] == ['status']:
        return subprocess.CompletedProcess(command, 0, 'Kill switch: ACTIVE. Nothing leaves this machine except through the tunnel.\n', '')
    return subprocess.CompletedProcess(command, 0, '192.0.2.10:443 (VLESS REALITY, cover site www.example.com)\n', '')


class FakeInput:
    def __init__(self, **kwargs):
        assert kwargs['password'] is True
        on = bool(arche.TUNNEL['summary']) and not arche.TUNNEL['direct']
        assert ('The tunnel is on.' in kwargs['header']) == on
        assert ('uses the network directly' in kwargs['header'].replace('\n', ' ')) != on
        self.refused = kwargs['validator_callback']

    async def show(self):
        # Like InputScreen: a refused link shows the reason and the field stays.
        while (value := inputs.pop(0)) is not None and (reason := self.refused(value)):
            notices.append(reason)
        return Result(ResultType.Skip) if value is None else Result(ResultType.Selection, _data=value)


class FakeNotify:
    def __init__(self, header):
        notices.append(header)

    async def show(self):
        return Result.true()


class FakeLoading:
    def __init__(self, header=None, data_callback=None):
        self.callback = data_callback

    async def show(self):
        return Result(ResultType.Selection, _data=self.callback())


with patch('archinstall.arche.subprocess.run', side_effect=fake_run), patch('archinstall.arche.Input', FakeInput), \
        patch('archinstall.arche.Notify', FakeNotify), patch('archinstall.arche.Loading', FakeLoading):
    summary = asyncio.run(arche.select_tunnel(None))
assert summary == '192.0.2.10:443 (VLESS REALITY, cover site www.example.com)'
assert notices == ['the link is not valid.']
assert [command for command, _ in commands] == [['arche-tunnel', 'check', '-'], ['arche-tunnel', 'check', '-'],
                                                ['arche-tunnel', 'check', '-'], ['arche-tunnel', 'set', '-'],
                                                ['arche-tunnel', 'status'], ['arche-tunnel', 'test', '--wait', '45']]
assert all(link not in ' '.join(command) for command, _ in commands)
assert arche.TUNNEL == {'link': link, 'summary': summary, 'connected': True, 'direct': False}
assert 'arche-tunnel' in package_plan(config)
assert link not in str(config.safe_config()) and 'pbk' not in config.user_config_to_json()
assert arche.tunnel_summary(config) == f'Tunnel: {summary}' and arche.preview_tunnel(tunnel_item).startswith('value\non\n192.0.2.10:443\n\nfiles\n')
manual = ArchConfig.from_config({'network_config': {'type': 'manual', 'nics': [{'iface': 'eth0', 'dhcp': True}]}}, Arguments())
assert 'use DHCP' in arche.tunnel_summary(manual)
with patch('archinstall.arche.subprocess.run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
    arche.configure_tunnel(Path('/mnt'))
    run.assert_called_once_with(['arch-chroot', '/mnt', 'arche-tunnel', 'set', '--offline', '-'],
                                input=link, capture_output=True, text=True, check=False)
with patch('archinstall.arche.subprocess.run', return_value=subprocess.CompletedProcess(
        [], 1, '', 'arche-tunnel: 192.0.2.10:443 does not answer')):
    try:
        arche.configure_tunnel(Path('/mnt'))
        raise AssertionError('a failed tunnel setup must stop the installation')
    except RuntimeError as error:
        # The message reaches install.log: it must not name the server.
        assert '192.0.2.10' not in str(error), error
# A tunnel that the live system already uses is the new system's tunnel too, also when the step is skipped.
with TemporaryDirectory() as directory:
    stored = Path(directory) / 'arche.json'
    with patch('archinstall.arche.TUNNEL_CONFIG', stored), patch('archinstall.arche.subprocess.run') as run:
        run.return_value = subprocess.CompletedProcess([], 0, f'Kill switch: ACTIVE.\nServer:      {summary}\nIPv6:        off\n', '')
        assert arche.live_tunnel() == {'link': None, 'summary': None, 'connected': False, 'direct': False} and not run.called
        stored.touch()
        assert arche.live_tunnel() == {'link': None, 'summary': summary, 'connected': True, 'direct': False}
        run.return_value.returncode = 1
        adopted = arche.live_tunnel()
        assert adopted == {'link': None, 'summary': summary, 'connected': False, 'direct': False}
        # Configured, but without its rules: everything goes out directly.
        run.return_value = subprocess.CompletedProcess([], 2, f'Kill switch: NOT ACTIVE.\nServer:      {summary}\n', '')
        assert arche.live_tunnel() == {'link': None, 'summary': summary, 'connected': False, 'direct': True}
        run.return_value = subprocess.CompletedProcess([], 2, 'Kill switch: BLOCKING EVERYTHING\n', '')
        assert arche.live_tunnel() == {'link': None, 'summary': None, 'connected': False, 'direct': False}
    with patch.dict(arche.TUNNEL, adopted), patch('archinstall.arche.subprocess.run',
                                                  return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
        assert 'arche-tunnel' in package_plan(config) and arche.tunnel_summary(config) == f'Tunnel: {summary}'
        arche.configure_tunnel(Path('/mnt'))
        run.assert_called_once_with(['arche-tunnel', 'set', '--stored', '--root', '/mnt'],
                                    input=None, capture_output=True, text=True, check=False)
# With a tunnel, Bluetooth is installed but not enabled.
with TemporaryDirectory() as target, patch('archinstall.arche.shutil.copytree'), \
        patch('archinstall.arche.shutil.copyfile'), patch('archinstall.arche.configure_tunnel') as configure:
    installation = Mock(target=Path(target), _kernel_params=[])
    tunneled = ArchConfig.from_config({'arche_tools': ['sway']}, Arguments())
    assert 'bluez' in package_plan(tunneled)
    prepare_target(installation, tunneled)
    configure.assert_called_once_with(Path(target))
    assert call('bluetooth.service') not in installation.enable_service.call_args_list
# The tunnel does not connect: the link is kept (the kill switch is already on) and the user is told.
inputs[:] = [link]
notices.clear()
with patch('archinstall.arche.subprocess.run', side_effect=lambda command, **kwargs: subprocess.CompletedProcess(
        command, 1 if command[1] == 'test' else 0, 'Kill switch: ACTIVE.\n' if command[1] == 'status' else summary, '')), patch('archinstall.arche.Input', FakeInput), \
        patch('archinstall.arche.Notify', FakeNotify), patch('archinstall.arche.Loading', FakeLoading):
    assert asyncio.run(arche.select_tunnel(None)) == summary
assert notices[0].startswith('No connection through the tunnel.') and 'no connection' in arche.preview_tunnel(tunnel_item)
# "set" fails: what the installer says about the connection comes from the rules that are loaded.
for error, rules, said in (
        ('arche-tunnel: the kill switch did not load:\nError\nThe tunnel is NOT on. Traffic goes out directly.\n', 'Kill switch: NOT ACTIVE.',
         'The tunnel did not start: the kill switch did not load:\nError\nThe tunnel is NOT on. Traffic goes out directly.'),
        ('arche-tunnel: the generated kill switch does not load:\nError\n', 'Kill switch: OFF.',
         'The tunnel did not start: the generated kill switch does not load:\nError\nThe tunnel is NOT on. Traffic goes out directly.'),
        # Another server, and its rules do not load: the old ones still block.
        ('arche-tunnel: the kill switch did not load:\nError\nThe kill switch still blocks everything outside the tunnel. Run "arche-tunnel set" again.\n',
         'Kill switch: ACTIVE.', 'The tunnel did not start: the kill switch did not load:\nError\nThe kill switch still blocks everything outside '
         'the tunnel. Run "arche-tunnel set" again.'),
        ('arche-tunnel: cannot read it.\n', 'Kill switch: ACTIVE.',
         'The tunnel did not start: cannot read it.\nThe kill switch still blocks everything outside the tunnel.')):
    inputs[:] = [link]
    notices.clear()
    arche.TUNNEL.update(link=None, summary=None, connected=False, direct=False)
    with patch('archinstall.arche.subprocess.run', side_effect=lambda command, **kwargs: subprocess.CompletedProcess(
            command, int(command[1] == 'set'), rules if command[1] == 'status' else summary, error if command[1] == 'set' else '')), \
            patch('archinstall.arche.Input', FakeInput), patch('archinstall.arche.Notify', FakeNotify), \
            patch('archinstall.arche.Loading', FakeLoading):
        assert asyncio.run(arche.select_tunnel(None)) == summary
    assert notices == [said], notices
    direct = 'ACTIVE.' not in rules or 'NOT' in rules
    assert ('traffic goes out directly' in arche.preview_tunnel(tunnel_item)) == direct
    assert ('everything is blocked' in arche.preview_tunnel(tunnel_item)) != direct
    assert ('traffic goes out directly' in arche.tunnel_summary(config)) == direct
inputs[:] = [None]
arche.TUNNEL['direct'] = True
with patch('archinstall.arche.subprocess.run') as run, patch('archinstall.arche.Input', FakeInput):
    asyncio.run(arche.select_tunnel(summary))
arche.TUNNEL['direct'] = False
# Installing without questions never loses the tunnel of the live system.
with patch('archinstall.arche.shutil.which', return_value='/usr/bin/arche-tunnel'), patch('archinstall.arche.subprocess.run') as run:
    good = f'Kill switch: ACTIVE. Nothing leaves.\nServer:      {summary}\n'
    other = f'Kill switch: ACTIVE. Nothing leaves.\n             It does not match the configuration, which changed.\nServer:      {summary}\n'
    blocked = 'Kill switch: BLOCKING EVERYTHING. Nothing leaves this machine, and there is no tunnel.\n'
    direct = f'Kill switch: NOT ACTIVE. Traffic can leave\nServer:      {summary}\n'
    damaged = 'The tunnel of this live system is damaged or half removed. '
    for code, output, script, silent, stored, refused in (
            (3, 'Kill switch: OFF.', 'minimal', True, {}, None), (3, 'Kill switch: OFF.', 'guided', True, {}, None),
            (0, good, 'guided', True, {'summary': summary}, None), (1, good, 'guided', True, {'summary': summary}, None),
            (0, good, 'guided', False, {'summary': summary}, None),
            (0, good, 'minimal', False, {'summary': summary}, 'without one'), (0, good, 'only_hd', True, {'summary': summary}, 'without one'),
            # Damaged, or "off" was interrupted: with or without questions, the new system would have no tunnel.
            *((2, blocked + server_line, 'guided', silent, {'summary': found}, damaged + 'Everything outside the tunnel is blocked.')
              for silent in (True, False) for server_line, found in (('', None), (f'Server:      {summary}\n', summary))),
            *((2, 'Kill switch: ACTIVE.\n', 'guided', silent, {}, damaged + 'Everything outside the tunnel is blocked.') for silent in (True, False)),
            *((2, 'Kill switch: NOT ACTIVE.\n', 'guided', silent, {}, damaged + 'Traffic goes out directly.') for silent in (True, False)),
            (2, other, 'guided', False, {'summary': summary}, damaged + 'Everything outside the tunnel is blocked.'),
            # The menu shows this one, and the new system gets the tunnel.
            (2, direct, 'guided', True, {'summary': summary, 'direct': True}, 'NOT on'), (2, direct, 'guided', False, {'summary': summary, 'direct': True}, None)):
        run.return_value = subprocess.CompletedProcess([], code, output, '')
        with patch.dict(arche.TUNNEL, stored):
            refusal = arche.tunnel_refusal(script, silent)
        assert refused in refusal if refused else refusal is None, (code, output, script, silent, refusal)
with patch('archinstall.arche.shutil.which', return_value=None):
    assert arche.tunnel_refusal('minimal', True) is None
# main.py asks before it does anything else.
import archinstall.main as installer_main
with patch('sys.argv', ['archinstall', '--script', 'minimal']), patch('os.getuid', return_value=0), \
        patch('archinstall.arche.tunnel_refusal', return_value='refused') as refusal, \
        patch.object(installer_main, '_check_online') as online, redirect_stdout(io.StringIO()) as output:
    assert installer_main.run() == 1 and output.getvalue() == 'refused\n' and not online.called
    refusal.assert_called_once_with('minimal', False)
# Skipping keeps the previous choice and runs nothing.
inputs[:] = [None, '']
with patch('archinstall.arche.subprocess.run') as run, patch('archinstall.arche.Input', FakeInput):
    assert asyncio.run(arche.select_tunnel('kept')) == 'kept'
    assert asyncio.run(arche.select_tunnel(None)) is None
    run.assert_not_called()
arche.TUNNEL.update(link=None, summary=None, connected=False, direct=False)
print('Tunnel step passed')
