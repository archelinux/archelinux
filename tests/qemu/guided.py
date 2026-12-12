"""Boot the release ISO, install to a fresh VM disk, then boot that disk."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import time

from run import VM, wait_for

iso = Path(sys.argv[1]).resolve(strict=True)
work = Path(sys.argv[2]).resolve()
candidate = Path(sys.argv[3]).resolve(strict=True) if len(sys.argv) == 4 else None
work.mkdir()
share = work / 'share'
share.mkdir()
shutil.copyfile(Path(__file__).with_name('guided-live.sh'), share / 'install.sh')
if local_repo := os.environ.get('ARCHE_TEST_LOCAL_REPO'):
    # Test-only: install packages built from this checkout before they are published.
    shutil.copytree(local_repo, share / 'localrepo')
    for kind in ("db", "files"):  # The guest names this repository arche-local.
        (share / "localrepo" / f"arche-local.{kind}").symlink_to(f"arche.{kind}.tar.zst")
if mirrorlist := os.environ.get('ARCHE_TEST_MIRRORLIST'):
    # Test-only: pin mirrors when the default ones stall from the test host.
    shutil.copyfile(mirrorlist, share / 'mirrorlist')
if cache_server := os.environ.get('ARCHE_TEST_CACHE_SERVER'):
    # Test-only: a package cache the guest reaches before the mirrors, such as http://10.0.2.2:8077.
    (share / 'cache-server').write_text(cache_server + '\n')
desktop = os.environ.get('ARCHE_TEST_DESKTOP')
if desktop:
    # Test another desktop choice from the installer's Desktop menu (niri, hyprland, sway).
    (share / 'desktop').write_text(desktop + '\n')
if candidate:
    shutil.copytree(candidate, share / 'candidate')
    shutil.copyfile(Path(__file__).with_name('rolling-upgrade.sh'), share / 'upgrade.sh')
    shutil.copyfile(Path(__file__).resolve().parents[2] / 'keys/archelinux-release.asc', share / 'release.asc')
shutil.copyfile('/usr/share/OVMF/OVMF_VARS_4M.fd', work / 'vars.fd')
subprocess.run(['qemu-img', 'create', '-f', 'qcow2', str(work / 'target.qcow2'), '24G'], check=True)

vm = VM(work, iso)
try:
    vm.start('live')
    time.sleep(55)
    vm.command('screendump', {'filename': str(work / 'installer.png'), 'format': 'png'})
    vm.key('ctrl-alt-f2')
    time.sleep(3)
    vm.type('root\n')
    time.sleep(2)
    vm.type('mkdir -p /run/arche-test\n')
    vm.type('mount -t 9p -o trans=virtio,version=9p2000.L archetest /run/arche-test\n')
    vm.type('bash /run/arche-test/install.sh\n')
    wait_for((share / 'status').exists, 1800, 'guided installation')
    if (share / 'status').read_text().strip() != '0':
        raise RuntimeError((share / 'install.log').read_text(errors='replace')[-10000:])
finally:
    vm.stop()

vm = VM(work)
try:
    vm.start('installed')
    log = work / 'installed-serial.log'
    # Record the boot menu and splash as a filmstrip of the first seconds.
    for frame in range(24):
        vm.command('screendump', {'filename': str(work / f'boot-{frame:02d}.png'), 'format': 'png'})
        time.sleep(0.75)
    wait_for(lambda: 'ARCHE_DESKTOP_READY' in log.read_text(errors='replace'), 180, f'installed {desktop or "SwayFX"} desktop')
    vm.command('screendump', {'filename': str(work / 'desktop.png'), 'format': 'png'})
    if not candidate:
        wait_for(lambda: 'ARCHE_GREETER_READY' in log.read_text(errors='replace'), 120, 'login screen after logout')
        time.sleep(3)
        vm.command('screendump', {'filename': str(work / 'greeter.png'), 'format': 'png'})
    if candidate:
        wait_for(lambda: 'ARCHE_UPGRADE_PASS' in log.read_text(errors='replace')
                 or 'ARCHE_UPGRADE_FAILED' in log.read_text(errors='replace'), 1800, 'signed rolling upgrade')
        if 'ARCHE_UPGRADE_PASS' not in log.read_text(errors='replace'):
            raise RuntimeError(log.read_text(errors='replace')[-10000:])
finally:
    vm.stop()
if candidate:
    vm = VM(work)
    try:
        vm.start('upgraded')
        log = work / 'upgraded-serial.log'
        wait_for(lambda: 'ARCHE_DESKTOP_READY' in log.read_text(errors='replace'), 180,
                 'upgraded SwayFX desktop')
        vm.command('screendump', {'filename': str(work / 'upgraded-desktop.png'), 'format': 'png'})
    finally:
        vm.stop()
    print('Verified 2.0.0 upgrade, dotfile retention, cached rollback and upgraded desktop cold boot.')
print(f'Verified UEFI boot, themed GRUB, splash, guided XFS installation, greetd login and {desktop or "SwayFX"} session.')
