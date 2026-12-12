"""Sway layered defaults, arche-defaults and arche-session."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
share = root / 'pkgs/arche-tui-stack/files/usr/share/arche'
skel = share / 'skel'
defaults_tool = root / 'pkgs/arche-tui-stack/files/usr/bin/arche-defaults'
session_tool = root / 'pkgs/arche-boot/arche-session'

# The user's Sway file is a stub that loads the packaged defaults and nothing else.
code = [entry for entry in (skel / '.config/sway/config').read_text().splitlines()
        if entry.strip() and not entry.lstrip().startswith('#')]
assert code == ['include /usr/share/arche/sway/config'], code
assert (share / 'sway/config').is_file()
# Only Sway is configured by archelinux; other desktops keep their stock files.
for stock in ('niri', 'hypr'):
    assert not (share / stock).exists() and not (skel / '.config' / stock).exists(), stock
assert not (share / 'waybar').exists()
assert not (root / 'pkgs/arche-tui-stack/files/usr/lib/arche/arche-waybar').exists()
# Dark mode is a Sway preference: arche-swayfx ships it, the workspace package does not.
override = '90_arche-dark.gschema.override'
assert override in (root / 'pkgs/arche-swayfx/PKGBUILD').read_text()
assert override not in (root / 'pkgs/arche-tui-stack/PKGBUILD').read_text()
assert "color-scheme='prefer-dark'" in (root / 'pkgs/arche-swayfx' / override).read_text()

with tempfile.TemporaryDirectory() as directory:
    home = Path(directory)
    env = dict(os.environ, HOME=str(home), ARCHE_SKEL=str(skel))
    env.pop('XDG_CONFIG_HOME', None)
    def defaults(*args, check=True):
        result = subprocess.run(['sh', str(defaults_tool), *args], env=env, text=True, capture_output=True)
        assert (result.returncode == 0) == check, (args, result.stdout, result.stderr)
        return result.stdout
    listed = defaults('list')
    assert [line.split()[0] for line in listed.splitlines()] == ['sway', 'waybar', 'foot', 'fuzzel', 'mako'], listed
    assert 'sway     missing' in listed
    assert 'Restored' in defaults('reset', 'sway')
    assert (home / '.config/sway/config').read_text() == (skel / '.config/sway/config').read_text()
    assert 'sway     default' in defaults('list')
    with (home / '.config/sway/config').open('a') as config:
        config.write('gaps inner 0\n')
    assert 'sway     changed' in defaults('list')
    assert '+gaps inner 0' in defaults('diff', 'sway', check=False)
    assert 'Moved your sway configuration' in defaults('reset', 'sway')
    backups = list((home / '.config').glob('sway.bak-*'))
    assert len(backups) == 1 and 'gaps inner 0' in (backups[0] / 'config').read_text()
    assert defaults('path', 'sway').strip() == '/usr/share/arche/sway/config'
    assert defaults('path', 'waybar').strip() == f'{skel}/.config/waybar'
    for other in ('niri', 'hypr', 'gnome'):
        defaults('reset', other, check=False)
    defaults('reset', check=False)

    # arche-session always starts Sway for the archelinux Sway login.
    bin_dir = home / 'bin'
    bin_dir.mkdir()
    stub = bin_dir / 'sway'
    stub.write_text('#!/bin/sh\necho "sway:$XDG_CURRENT_DESKTOP:$XDG_SESSION_TYPE:$*"\n')
    stub.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:/usr/bin:/bin')
    result = subprocess.run(['sh', str(session_tool)], env=env, text=True, capture_output=True)
    assert result.returncode == 0 and result.stdout.strip().startswith('sway:sway:wayland:'), result
print('Sway defaults, arche-defaults and arche-session checks passed')
