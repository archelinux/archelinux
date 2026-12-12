"""Layered desktop defaults, generated bar layouts, arche-defaults and arche-session."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
share = root / 'pkgs/arche-tui-stack/files/usr/share/arche'
skel = share / 'skel'
defaults_tool = root / 'pkgs/arche-tui-stack/files/usr/bin/arche-defaults'
session_tool = root / 'pkgs/arche-boot/arche-session'

# Each user file is a stub that loads the packaged defaults and nothing else.
for user_file, line, defaults in (
    ('.config/sway/config', 'include /usr/share/arche/sway/config', 'sway/config'),
    ('.config/niri/config.kdl', 'include "/usr/share/arche/niri/config.kdl"', 'niri/config.kdl'),
    ('.config/hypr/hyprland.lua', 'dofile("/usr/share/arche/hypr/hyprland.lua")', 'hypr/hyprland.lua'),
):
    code = [entry for entry in (skel / user_file).read_text().splitlines()
            if entry.strip() and not entry.lstrip().startswith(('#', '//', '--'))]
    assert code == [line], (user_file, code)
    assert (share / defaults).is_file()
for defaults in ('niri/config.kdl', 'hypr/hyprland.lua'):
    text = (share / defaults).read_text()
    assert '/usr/lib/arche/arche-waybar' in text and 'twin-blades.jpg' in text and 'swaylock' in text
    assert '#998f9f' in text or '998f9f' in text

# The Niri and Hyprland bars are the Sway bar with compositor modules swapped in.
sway_bar = json.loads((skel / '.config/waybar/config.jsonc').read_text())
def shared(layout, prefix):
    return {key: value for key, value in layout.items() if not key.startswith(('modules-', prefix))}
for name in ('niri', 'hyprland'):
    text = (share / f'waybar/{name}.jsonc').read_text()
    layout = json.loads(''.join(line for line in text.splitlines(True) if not line.startswith('//')))
    modules = [module for key in layout if key.startswith('modules-') for module in layout[key]]
    assert not [module for module in modules if module.startswith('sway/')]
    assert layout['modules-left'][0] == f'{name}/workspaces' and f'{name}/language' in modules
    assert shared(layout, f'{name}/') == shared(sway_bar, 'sway/'), f'{name}.jsonc is out of date with the Sway bar'

with tempfile.TemporaryDirectory() as directory:
    home = Path(directory)
    env = dict(os.environ, HOME=str(home), ARCHE_SKEL=str(skel))
    env.pop('XDG_CONFIG_HOME', None)
    def defaults(*args, check=True):
        result = subprocess.run(['sh', str(defaults_tool), *args], env=env, text=True, capture_output=True)
        assert (result.returncode == 0) == check, (args, result.stdout, result.stderr)
        return result.stdout
    assert 'sway     missing' in defaults('list')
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
    assert defaults('path', 'niri').strip() == '/usr/share/arche/niri/config.kdl'
    defaults('reset', 'gnome', check=False)
    defaults('reset', check=False)

    # arche-session: argument, environment, user choice, installer choice, first installed.
    bin_dir = home / 'bin'
    bin_dir.mkdir()
    for name in ('sway', 'niri-session', 'start-hyprland', 'niri', 'hyprland'):
        stub = bin_dir / name
        stub.write_text(f'#!/bin/sh\necho "{name}:$XDG_CURRENT_DESKTOP"\n')
        stub.chmod(0o755)
    base = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:/usr/bin:/bin')
    base.pop('XDG_CONFIG_HOME', None)
    base.pop('ARCHE_SESSION', None)
    def session(*args, **changes):
        result = subprocess.run(['sh', str(session_tool), *args], env=base | changes, text=True, capture_output=True)
        return result.returncode, result.stdout.strip()
    assert session() == (0, 'sway:sway')
    assert session('niri') == (0, 'niri-session:niri')
    assert session(ARCHE_SESSION='hyprland') == (0, 'start-hyprland:Hyprland')
    (home / '.config/arche').mkdir(parents=True)
    (home / '.config/arche/session').write_text('niri\n')
    assert session() == (0, 'niri-session:niri')
    assert session('sway') == (0, 'sway:sway')
    assert session('gnome')[0] == 1
print('Layered desktop defaults, bar layouts, arche-defaults and arche-session checks passed')
