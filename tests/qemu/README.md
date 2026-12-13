# Disposable UEFI installation acceptance

Run from the repository root on a Linux host with KVM, QEMU, OVMF, and Python:

```sh
sudo python3 tests/qemu/run.py out/rc1/archelinux-YYYY.MM.DD-x86_64.iso \
  2>&1 | tee tests/install-test.log
```

The runner creates a fresh 25 GiB qcow2 disk under `out/e2e/`, installs from
that ISO, removes the CD-ROM, and cold-boots Zen and LTS separately. Existing
disks are never overwritten. Use `--work` to choose another fresh directory.
Package downloads use the target disk cache. An optional share/cache/ containing
public package archives is offered as a test-only pacman CacheServer; official
signature checks still apply, repository databases come from the official mirror,
and the cache URL is removed before the installed-system test. Missing cached
packages fall back to the mirror. Official repositories must remain reachable.

Only the disposable work directory is shared with the guest. The installer uses
explicit `--unattended --disk /dev/vda --erase-disk /dev/vda --locked-accounts`
arguments. The guest has locked accounts, a test-only console autologin, and a
root test-control service. These fixtures are not included in shipped packages
or the ISO. Do not distribute the qcow2 as an installed release image.

Logs, serial output, and guest command results are retained in the work directory.
Screenshots are written under `out/e2e-*.png`. The 1 GiB ESP is mounted at `/boot`;
the remaining partition uses XFS. Linux reports `allocsize=64M` as `65536k` in
`findmnt`; the verifier accepts this equivalent spelling and checks the literal
`64M` setting in fstab.

The live-ISO bootstrap uses QMP keyboard input after a 60-second boot allowance.
All disk installation, verification, and desktop interaction thereafter is
scripted. Slow machines may require increasing that boot allowance.

The test exercises virtual hardware, not proprietary NVIDIA/CUDA driver loading,
physical Wi-Fi, suspend/resume, or the BIOS installation path.

## Tunnel leak test

Build the `xray` and `arche-tunnel` packages into a directory, then build a
minimal installed system with the tunnel configured. This step needs Arch Linux
(pacstrap) as root, for example in a privileged Arch container:

```sh
sudo bash tests/qemu/tunnel-image.sh REPO_DIR out/tunnel-image
sudo python3 tests/qemu/tunnel-leak.py out/tunnel-image REPO_DIR --work out/tunnel-leak
```

The leak test runs an Xray VLESS+REALITY server on the host. The guest reaches it
on its own network at 10.0.2.2 and, in one boot, at another address of the host
that is behind the default gateway (QEMU's user-mode network is the router). The
test records every frame of the guest's network device from power-on with QEMU's
filter-dump. The captures cover:

- DNS, connections, ping, IPv6, raw packet sockets, a stopped and a killed Xray,
  and network restarts
- repeated `nftables.service` restarts with a `flush ruleset` configuration
  while traffic tries to leave
- a neighbor on the local network that sends ARP, ICMP, TCP, UDP, IGMP and IPv6
  router advertisements to the guest, and tries to route through it
- containers behind a bridge with a Docker-like accept-all firewall, a bridged
  physical interface, macvlan, ipvlan and macvtap, with forged EAPOL, DHCP, ARP
  and marked frames
- a neighbor that uses a bridge with the physical interface in it as a router,
  while a container on that bridge must keep its connection
- Docker and Podman containers, also on the host's network, that try AF_XDP
  sockets, 32-bit system calls and io_uring
- simulated Wi-Fi (mac80211_hwsim), recorded at the access point, with a new
  address after iwd restarts, and with the WPA handshake sent by the driver and
  through a packet socket
- refused package removal, upgrades of `arche-tunnel` and `xray`,
  `arche-tunnel off`, and `set` while the normal network is running and while the
  computer is busy
- `off` and `set` interrupted at several points and run again, and a program that
  starts systemd-networkd in between
- the MAC addresses: `off` twice and then `set`, an interrupted `off` run again and
  then `set`, an address that the user set before `set`, a `.link` file that comes
  before the one of the tunnel, a card that is plugged in again, a card that refuses
  a new address, and suspend
- boots with `nftables.service` enabled, with the rules file missing, with the
  kill switch masked, with a damaged configuration and with an interrupted
  `arche-tunnel off`; the last three must not send a single frame, while a
  neighbor's requests show that the capture records

It fails if the guest sends anything except ARP for its own address, DHCPv4 with
nothing but the options of the RFC 7844 anonymity profile, or REALITY connections
to the tunnel server, or if the host name or machine ID appear in any frame. At the
end it compares the addresses in all captures: no MAC address, no IPv6 address made
from one and no DHCP client ID may be in both direct and tunnel traffic. After
`arche-tunnel off`, direct traffic is captured as a control: forged frames, AF_XDP,
DNS and plain connections must work and each kind must be reported as a leak. The
server needs internet access. Captures and `results.json` stay in the work
directory.

## Acceptance record — 2026-11-11

The final fresh-disk run used out/rc5/archelinux-2026.11.10-x86_64.iso and
out/e2e-rc5/. It exited successfully with ARCHE_E2E_PASS. The ISO was promoted
to out/archelinux-2026.11.10-x86_64.iso without changing its contents.
Both Zen (7.2.15-zen1-1-zen) and LTS (6.18.62-1-lts) passed the complete suite.

No manual interaction was needed during the final install-to-desktop run.
Earlier failed attempts remain in tests/install-test.log.

Issues fixed before acceptance:

- Added explicit unattended UEFI partitioning, mounted-disk guards, a repeated
  erase-disk argument, a 1 GiB ESP, and explicitly locked test accounts.
- Locale validation now handles the whitespace in Arch's locale.gen.
- The live ISO now includes an enabled official HTTPS mirror; missing server
  configuration is detected before formatting.
- The installer initializes fresh live Arch keyring trust before formatting.
  Official package signatures remain required; only the bundled Arche staging
  repository has relaxed trust.
- Neovim now checks for an actual Treesitter parser before starting highlighting.
  Filetypes without a seeded parser, including SVG, open and split without errors.
- The Waybar status modules share one pill background, removing the network
  module's broken left seam when optional audio/backlight widgets disappear.

Harness corrections included closing QMP streams, encoding comma key events,
creating the test-only service enablement symlink directly, testing reflink on
XFS under /var/tmp rather than tmpfs /tmp, and explicitly loading the user init
when invoking Neovim's Lua-script mode. These are test-fixture changes; console
autologin and the root control service are not part of the released ISO defaults.

Screenshots were inspected after capture. The refreshed Fuzzel capture shows
two Neovim panes without the earlier parser error. The live and installed
desktop captures show the text-free SVG logo and continuous network pill.
These visual checks cover wired/offline layout, not physical Wi-Fi operation
or a full accessibility audit.
