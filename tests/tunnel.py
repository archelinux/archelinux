"""Static checks for the Xray tunnel: share links, generated configs, kill switch and unit ordering."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import fnmatch
import importlib.machinery
import importlib.util
import io
import json
import os
import random
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'pkgs/arche-tunnel'
loader = importlib.machinery.SourceFileLoader('arche_tunnel', str(PACKAGE / 'arche-tunnel'))
spec = importlib.util.spec_from_loader(loader.name, loader)
tunnel = importlib.util.module_from_spec(spec)
loader.exec_module(tunnel)

UUID = '0e3f6c8a-1b2c-4d5e-8f90-123456789abc'
PBK = 'yCd5wIDXPsjG5YYRH49cqfSZLmfYEltPiIVVN15KV20'
PQV = 'A' * 2602 + 'w'  # 1952 bytes, canonical base64url
BASE = f'vless://{UUID}@203.0.113.7:443?security=reality&sni=www.example.com&pbk={PBK}&flow=xtls-rprx-vision'


def link(**params):
    """BASE with parameters replaced, added (value) or removed (None)."""
    text = BASE
    for key, value in params.items():
        text = re.sub(rf'&{key}=[^&#]*|(?<=\?){key}=[^&#]*&?', '', text)
        if value is not None:
            text += f'&{key}={value}'
    return text


class Systemd:
    """Just enough of systemctl for "set" and "off", with sockets that start their service again."""
    SOCKETS = ('systemd-networkd.socket', 'systemd-networkd-varlink.socket', 'systemd-resolved-varlink.socket')

    def __init__(self, enabled=(), missing=()):
        self.active = {*self.SOCKETS, 'systemd-networkd.service', 'systemd-resolved.service'}
        self.enabled, self.missing = set(enabled), set(missing)
        self.busy = 0  # how many of the next stops a program cancels by starting networkd through D-Bus
        self.broken = set()  # services that do not start
        self.before = lambda command: None
        self.started = []

    def run(self, *command, **kwargs):
        self.before(command)
        code, out = 0, ''
        units = [word for word in command[2:] if not word.startswith('-')]
        if command[:2] == ('systemctl', 'list-units'):
            out = ''.join(f'{unit} loaded active running x\n' for unit in sorted(self.active)
                          if any(fnmatch.fnmatchcase(unit, pattern) for pattern in units))
        elif command[:2] == ('systemctl', 'show'):
            out = 'not-found\n' if units[0] in self.missing else 'loaded\n'
        elif command[:2] == ('systemctl', 'stop') and self.missing & set(units):
            code = 5
        elif command[:2] == ('systemctl', 'stop'):
            self.active -= set(units)
            # A socket that still listens starts its service at once, which cancels the stop.
            if self.busy or any(unit.split('-varlink')[0].removesuffix('.socket') + '.service' in units
                                for unit in self.active if unit.endswith('.socket')):
                self.busy = max(0, self.busy - 1)
                self.active.add('systemd-networkd.service')
                code = 1
        elif command[:2] in (('systemctl', 'start'), ('systemctl', 'restart')):
            for unit in units:
                service = unit.split('-varlink')[0].removesuffix('.socket') + '.service'
                if unit in self.broken | self.missing or unit.endswith('.socket') and service in self.active:
                    code = 1
                else:
                    self.active.add(unit)
                    self.started.append(unit)
        return subprocess.CompletedProcess(command, code, out)

    def patches(self):
        return (patch.object(tunnel, 'run', self.run), patch.object(tunnel, 'active', lambda unit: unit in self.active),
                patch.object(tunnel, 'enabled', lambda unit: unit in self.enabled))


SECRETS = ('unsafe', 'grpc', 'cdn.', '/ws', 'h2', '169.254', '240.0')  # values that are rejected below


def rejected(text, fragment=''):
    try:
        tunnel.parse_link(text)
    except tunnel.LinkError as error:
        assert fragment in str(error), (text, error)
        for secret in (UUID, PBK, '203.0.113.7', 'example.com', *SECRETS):
            assert secret not in str(error), ('errors must not repeat values', error)
        return
    raise AssertionError(f'accepted: {text}')


# Valid links.
server = tunnel.parse_link(BASE)
assert server == {'address': '203.0.113.7', 'port': 443, 'id': UUID, 'server_name': 'www.example.com',
                  'fingerprint': 'chrome', 'public_key': PBK, 'short_id': '', 'spider_x': '/'}
full = tunnel.parse_link(f'  vless://{UUID.upper()}@10.0.2.2:8443/?type=tcp&encryption=none&security=reality'
                         f'&sni=WWW.Example.com&fp=firefox&pbk={PBK}&sid=0123ABCD&spx=%2Fsearch%3Fq%3D1'
                         f'&flow=xtls-rprx-vision&headerType=none&host=&path=&alpn=&packetEncoding=xudp'
                         f'&allowInsecure=0&pqv={PQV}#Ali%27s%20server\n')
assert full['address'] == '10.0.2.2' and full['port'] == 8443 and full['id'] == UUID
assert full['server_name'] == 'www.example.com' and full['fingerprint'] == 'firefox'
assert full['short_id'] == '0123abcd' and full['spider_x'] == '/search?q=1' and full['mldsa65_verify'] == PQV
assert tunnel.parse_link(link(type='raw', fp='safari'))['fingerprint'] == 'safari'

# Invalid links.
for text, fragment in [
    ('', 'No share link'),
    (BASE + '\n' + BASE, 'exactly one'),
    (BASE + 'x' * 8192, 'exactly one'),
    (BASE.replace('www.example.com', 'www.exämple.com'), 'non-ASCII'),
    (BASE.replace('vless://', 'VLESS://'), 'Only vless'),
    (BASE.replace('vless://', 'vmess://'), 'Only vless'),
    (BASE.replace('vless://', 'trojan://'), 'Only vless'),
    (BASE.replace('vless://', 'ss://'), 'Only vless'),
    (BASE.replace(UUID, 'not-a-uuid'), 'UUID'),
    (BASE.replace(UUID, UUID + '@x'), 'form vless'),
    (BASE.replace('203.0.113.7', 'vpn.example.com'), 'IPv4 address, not a name'),
    (BASE.replace('203.0.113.7', '[2001:db8::1]'), 'IPv6'),
    (BASE.replace('203.0.113.7', '203.0.113.07'), 'IPv4'),
    (BASE.replace('203.0.113.7', '0x7f.0.0.1'), 'IPv4'),
    (BASE.replace('203.0.113.7', '127.0.0.1'), 'cannot be a tunnel server'),
    (BASE.replace('203.0.113.7', '0.0.0.0'), 'cannot be'),
    (BASE.replace('203.0.113.7', '224.0.0.251'), 'cannot be'),
    (BASE.replace('203.0.113.7', '169.254.1.1'), 'cannot be'),
    (BASE.replace('203.0.113.7', '240.0.0.1'), 'cannot be'),
    (BASE.replace('203.0.113.7', '198.18.0.2'), 'cannot be'),
    (BASE.replace(':443', ':0'), 'port'),
    (BASE.replace(':443', ':65536'), 'port'),
    (BASE.replace(':443', ':0443'), 'port'),
    (BASE.replace(':443', ''), 'port'),
    (link(security='tls'), 'REALITY'),
    (link(security='none'), 'REALITY'),
    (link(security=None), 'no security'),
    (link(pbk=None), 'no pbk'),
    (link(sni=None), 'no sni'),
    (link(flow=None), 'no flow'),
    (link(flow='xtls-rprx-vision-udp443'), 'flow='),
    (link(type='ws'), 'transport (type)'),
    (link(type='grpc'), 'transport (type)'),
    (link(type='xhttp'), 'transport (type)'),
    (link(type='kcp'), 'transport (type)'),
    (link(encryption='mlkem768x25519plus.native.0rtt.abc'), 'VLESS encryption'),
    (link(fp='unsafe'), 'fingerprint (fp)'),
    (link(fp='hellogolang'), 'fingerprint (fp)'),
    (link(fp='random'), 'fingerprint (fp)'),
    (link(fp='randomized'), 'fingerprint (fp)'),
    (link(fp='360'), 'fingerprint (fp)'),
    (link(pbk=PBK[:-1]), 'pbk'),
    (link(pbk=PBK + 'A'), 'pbk'),
    (link(pbk='+' + PBK[1:]), 'pbk'),
    (link(pbk=PBK + '='), 'pbk'),
    (link(sid='abc'), 'sid'),
    (link(sid='0123456789abcdef00'), 'sid'),
    (link(sid='zz'), 'sid'),
    (link(spx='search'), 'spx'),
    (link(pqv='AAAA'), 'pqv'),
    (link(sni='192.0.2.1'), 'sni'),
    (link(sni='localhost'), 'sni'),
    (link(sni='-bad.example.com'), 'sni'),
    (link(allowInsecure='1'), 'allowInsecure'),
    (link(headerType='http'), 'headerType'),
    (link(host='cdn.example.com'), 'value of host'),
    (link(path='%2Fws'), 'value of path'),
    (link(serviceName='grpc'), 'value of serviceName'),
    (link(alpn='h2'), 'value of alpn'),
    (link(packetEncoding='packet'), 'value of packetEncoding'),
    (link(extra='1'), 'Unknown parameter extra'),
    (link(fragment='1'), 'Unknown parameter'),
    (BASE + f'&pbk={PBK}', 'appears twice'),
    (BASE + '&sni%3D=x', 'Unknown parameter'),
    (BASE + '&bad', 'malformed parameter'),
    (BASE + '&spx=%2', 'percent-escape'),
    (BASE + '&spx=%2F%0A', 'control'),
    (BASE + '&spx=%2F%20', 'spaces'),
]:
    rejected(text, fragment)

# Generated Xray configuration: one server, no direct route, nothing logged.
config = tunnel.xray_config(full)
json.loads(json.dumps(config))
assert config['log'] == {'loglevel': 'none', 'access': 'none', 'error': 'none', 'dnsLog': False}
assert [(item['tag'], item['protocol']) for item in config['outbounds']] == [('proxy', 'vless'), ('block', 'blackhole')]
assert 'freedom' not in json.dumps(config) and 'dns' not in config and 'api' not in config
assert config['inbounds'] == [{'tag': 'tun', 'protocol': 'tun', 'settings': {'name': 'xray0', 'mtu': 1500}}]
assert config['routing'] == {'domainStrategy': 'AsIs', 'rules': [
    {'type': 'field', 'inboundTag': ['tun'], 'outboundTag': 'proxy'},
    {'type': 'field', 'network': 'tcp,udp', 'outboundTag': 'block'}]}
proxy = config['outbounds'][0]
assert proxy['settings'] == {'address': '10.0.2.2', 'port': 8443, 'id': UUID, 'flow': 'xtls-rprx-vision', 'encryption': 'none'}
assert proxy['streamSettings'] == {'network': 'raw', 'security': 'reality', 'realitySettings': {
    'serverName': 'www.example.com', 'fingerprint': 'firefox', 'password': PBK, 'shortId': '0123abcd',
    'spiderX': '/search?q=1', 'mldsa65Verify': PQV}}
assert "Ali" not in json.dumps(config), 'the remark must not reach the disk'
assert tunnel.summary(full) == '10.0.2.2:8443 (VLESS REALITY, cover site www.example.com)'

# Kill switch: the complete list of what may pass.
MARK = ('0x5ac31e07', '5ac3:1e00')
rules = tunnel.kill_switch(server, 968, 976, MARK)
assert UUID not in rules and PBK not in rules
VIRTUAL = ('{ "bridge", "veth", "tun", "macvlan", "macvtap", "ipvlan", "ipvtap", "vlan", "dummy", "bond", "team", '
           '"wireguard", "vxlan", "geneve", "vrf", "ifb" }')


def accepts(rules):
    return [line.strip() for line in rules.splitlines() if line.strip().endswith('accept')]


assert accepts(rules) == [
    'iifname "lo" accept',
    'ct state established,related accept',
    'meta nfproto ipv4 udp sport 67 udp dport 68 accept',
    # Forwarding into the tunnel only from container and VM interfaces, never from the LAN.
    'meta iifkind { "bridge", "veth", "tun" } oifname "xray0" accept',
    'iifname "xray0" ct state established,related accept',
    'oifname "lo" accept',
    'oifname "xray0" accept',
    'meta skuid 968 ip daddr 203.0.113.7 tcp dport 443 ct mark set 0x5ac31e07 meta mark set 0x5ac31e07 meta priority set 5ac3:1e00 accept',
    # Only connections Xray opened (ct mark), not any process's.
    'ip daddr 203.0.113.7 tcp dport 443 ct mark 0x5ac31e07 ct state established ct direction original '
    'meta mark set 0x5ac31e07 meta priority set 5ac3:1e00 accept',
    'meta nfproto ipv4 meta skuid 976 udp sport 68 udp dport 67 accept',
    'iifname { "veth*", "vnet*", "tap*" } oifname { "veth*", "vnet*", "tap*" } accept',
    # netdev egress on every interface: physical ones send only what this machine's stack marked.
    'oifname "lo" accept',
    f'meta oifkind {VIRTUAL} accept',
    # Wi-Fi authentication only from root in this network namespace, and not through a macvtap interface.
    'meta skuid 0 ether type 0x888e accept',
    'meta mark 0x5ac31e07 meta priority 5ac3:1e00 ether type arp accept',
    'meta mark 0x5ac31e07 meta priority 5ac3:1e00 ip daddr 203.0.113.7 tcp dport 443 accept',
    'meta skuid 976 udp sport 68 udp dport 67 accept',
], accepts(rules)
# Xray's own connections stay out of the tunnel, and the tunnel's address stays in it.
assert re.search(r'oifname "xray0" meta skuid 968 drop\n\t\toifname "xray0" ip daddr 203.0.113.7 tcp dport 443 ct mark 0x5ac31e07 drop\n'
                 r'\t\toifname "xray0" accept\n\t\t#[^\n]*\n\t\tip saddr 198.18.0.0/30 drop\n', rules)
egress = rules.split('table netdev arche_tunnel {')[1]
# A physical interface sends nothing with an address from a manufacturer.
assert egress.index(f'meta oifkind {VIRTUAL} accept') < egress.index('ether saddr & 02:00:00:00:00:00 == 00:00:00:00:00:00 drop') < egress.index(
    'meta skuid 0 ether type 0x888e accept')
assert egress.index(f'ether type 0x888e meta oifkind {VIRTUAL} drop') < egress.index(f'meta oifkind {VIRTUAL} accept')
hooks = r'type filter hook (\w+)(?: devices = \{ "\*" \})? priority filter; policy (\w+);'
assert re.findall(hooks, rules) == [
    ('input', 'drop'), ('forward', 'drop'), ('output', 'drop'), ('prerouting', 'accept'), ('forward', 'drop'), ('output', 'accept'), ('egress', 'drop')]
# What a bridge receives from a physical interface in it is marked, and dropped before any accept.
bridge = rules.split('table bridge arche_tunnel {')[1]
assert re.search(r'policy accept;\n\t\tmeta iifkind \{ "veth", "tun" \} return\n\t\tmeta mark set meta mark or 0x20000000\n\t\}', bridge)
forward = rules.split('chain forward {')[1]
assert forward.index('meta mark & 0x20000000 == 0x20000000 drop') < forward.index('accept')
assert 'meta mark set 0x5ac31e07 meta priority set 5ac3:1e00' in rules.split('table arp arche_tunnel {')[1]
for family in tunnel.FAMILIES:
    assert rules.index(f'delete table {family} arche_tunnel') < rules.index(f'table {family} arche_tunnel {{')
assert 'flush ruleset' not in rules and 'ip6' not in rules
# Nothing leaves while "set" switches over, and with no server at all.
quiet = tunnel.kill_switch(server, 968, 976, MARK, local=False)
assert [line for line in accepts(rules) if line not in accepts(quiet)] == [
    'meta nfproto ipv4 meta skuid 976 udp sport 68 udp dport 67 accept',
    'meta skuid 0 ether type 0x888e accept', 'meta mark 0x5ac31e07 meta priority 5ac3:1e00 ether type arp accept',
    'meta mark 0x5ac31e07 meta priority 5ac3:1e00 ip daddr 203.0.113.7 tcp dport 443 accept',
    'meta skuid 976 udp sport 68 udp dport 67 accept']
closed = tunnel.BLOCK_ALL
assert '203.0.113.7' not in closed and 'udp dport 67' not in closed and 'skuid' not in closed and 'ether type arp' not in closed
assert accepts(closed) == [line for line in accepts(rules) if not re.search('sport 68|ether type|203.0.113.7', line)]
assert re.findall(hooks, closed) == re.findall(hooks, rules)
nft = shutil.which('nft')
if nft:
    for text in (rules, quiet, closed):
        with tempfile.NamedTemporaryFile('w', suffix='.nft') as ruleset:
            ruleset.write(text)
            ruleset.flush()
            command = [nft, '-c', '-f', ruleset.name]
            if os.geteuid() != 0:
                command = ['unshare', '--user', '--map-root-user', '--net', *command]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode and os.geteuid() != 0 and 'unshare' in result.stderr:
                print('nft -c skipped: no user namespaces')
                break
            assert result.returncode == 0, result.stderr
    else:
        print('Kill switch rulesets passed nft -c')
else:
    print('nft -c skipped: nft is not installed')


# Unit files and configuration snippets.
def ini(path):
    """systemd-style file -> {section: {key: [values]}} (keys may repeat)."""
    sections, current = {}, None
    for raw in (PACKAGE / path).read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('['):
            current = sections.setdefault(line[1:-1], {})
            continue
        key, _, value = line.partition('=')
        current.setdefault(key.strip(), []).append(value.strip())
    return sections


def words(values):
    return {word for value in values for word in value.split()}


kill = ini('arche-kill-switch.service')
assert kill['Unit']['DefaultDependencies'] == ['no']
# No condition: a skipped unit satisfies Requires= and the network services would start without rules.
assert not [key for key in kill['Unit'] if key.startswith(('Condition', 'Assert'))]
assert {'network-pre.target', 'sysinit.target', 'systemd-networkd.service', 'iwd.service', 'systemd-resolved.service',
        'systemd-timesyncd.service'} <= words(kill['Unit']['Before'])
# Ordered against nothing that runs after sysinit.target, such as nftables.service: no ordering cycle.
assert kill['Unit']['After'] == ['local-fs.target']
assert 'network-pre.target' in words(kill['Unit']['Wants'])
assert 'PartOf' not in kill['Unit'] and 'ExecStop' not in kill['Service'] and 'ExecStopPost' not in kill['Service']
assert kill['Service']['Type'] == ['oneshot'] and kill['Service']['RemainAfterExit'] == ['yes']
assert kill['Service']['ExecStart'] == kill['Service']['ExecReload'] == ['/usr/bin/arche-tunnel apply --boot']
assert kill['Install']['WantedBy'] == ['sysinit.target']
requires = ini('requires-kill-switch.conf')
assert requires['Unit'] == {'Requires': ['arche-kill-switch.service'], 'After': ['arche-kill-switch.service']}
assert requires['Service'] == {'ExecStartPre': ['+/usr/bin/arche-tunnel guard %N']}
pkgbuild = (PACKAGE / 'PKGBUILD').read_text()
assert 'for unit in systemd-networkd iwd systemd-resolved systemd-timesyncd; do' in pkgbuild
assert '"$units/$unit.service.d/arche-kill-switch.conf"' in pkgbuild
assert 'ln -s ../arche-kill-switch.service "$units/sysinit.target.wants/arche-kill-switch.service"' in pkgbuild
nftables = ini('nftables.service.conf')
assert 'Unit' not in nftables, 'no ordering against the kill switch'
combined = ("/bin/sh -c 'if [ -e /etc/arche-tunnel/kill-switch.nft ] || [ -e /etc/xray/arche.json ]; then exec /usr/bin/nft -f /usr/lib/arche-tunnel/nftables.nft; "
            "else exec /usr/bin/nft -f /etc/nftables.conf; fi'")
assert nftables['Service'] == {
    'ExecStart': ['', combined], 'ExecReload': [combined],
    'ExecStopPost': ["/bin/sh -c '[ ! -e /etc/arche-tunnel/kill-switch.nft ] || exec /usr/bin/nft -f /etc/arche-tunnel/kill-switch.nft'"]}
assert [line for line in (PACKAGE / 'nftables.nft').read_text().splitlines() if not line.startswith('#')] == [
    'include "/etc/nftables.conf"', 'include "/etc/arche-tunnel/kill-switch.nft"']
assert 'nftables.nft containers.conf other-managers.conf -t "$pkgdir/usr/lib/arche-tunnel"' in pkgbuild
remove_hook, upgrade_hook = ini('arche-tunnel-remove.hook'), ini('arche-tunnel-upgrade.hook')
assert remove_hook['Trigger'] == {'Operation': ['Remove'], 'Type': ['Package'], 'Target': ['arche-tunnel', 'xray']}
assert remove_hook['Action']['When'] == ['PreTransaction'] and 'AbortOnFail' in remove_hook['Action']
assert remove_hook['Action']['Exec'] == ['/usr/bin/arche-tunnel removal-check']
assert upgrade_hook['Trigger'] == {'Operation': ['Upgrade'], 'Type': ['Package'], 'Target': ['arche-tunnel', 'xray']}
assert upgrade_hook['Action']['When'] == ['PostTransaction'] and upgrade_hook['Action']['Exec'] == ['/usr/bin/arche-tunnel apply']
assert 'install -Dm644 81-arche-tunnel.rules -t "$pkgdir/usr/lib/udev/rules.d"' in pkgbuild
# Every way that does not end in an accepted address leads to the mark that keeps systemd-networkd away from the card.
assert [line for line in (PACKAGE / '81-arche-tunnel.rules').read_text().splitlines() if not line.startswith('#')][-3:] == [
    'PROGRAM=="/usr/bin/arche-tunnel address $kernel", GOTO="arche_tunnel_end"', 'ENV{ID_NET_MANAGED_BY}="arche-tunnel"',
    'LABEL="arche_tunnel_end"']
assert 'arche-tunnel-remove.hook arche-tunnel-upgrade.hook -t "$pkgdir/usr/share/libalpm/hooks"' in pkgbuild

service = ini('arche-tunnel.service')
assert service['Unit']['Requires'] == ['arche-kill-switch.service']
assert service['Unit']['ConditionPathExists'] == ['/etc/xray/arche.json']
assert service['Service']['ExecStart'] == ['/usr/bin/xray run -c /etc/xray/arche.json']
# Xray holds no capabilities: networkd creates xray0 for the xray user.
assert 'AmbientCapabilities' not in service['Service']
assert service['Unit']['After'] == ['arche-kill-switch.service systemd-networkd.service']
xray0_netdev = ini('00-arche-tunnel-xray0.netdev')
assert xray0_netdev == {'NetDev': {'Name': ['xray0'], 'Kind': ['tun'], 'MTUBytes': ['1500']},
                        'Tun': {'User': ['xray'], 'Group': ['xray']}}
xray_pkgbuild = (ROOT / 'pkgs/xray/PKGBUILD').read_text()
assert 'tun-persistent.patch' in xray_pkgbuild
# arche-tunnel needs exactly the patched build in this repository.
xray_version, xray_release = (re.search(rf'^{key}=(\S+)$', xray_pkgbuild, re.M)[1] for key in ('pkgver', 'pkgrel'))
assert f"depends=('xray={xray_version}-{xray_release}' " in pkgbuild and int(xray_release) >= 2
for key, value in {'User': 'xray', 'Group': 'xray', 'Restart': 'always', 'StandardOutput': 'null', 'StandardError': 'null',
                   'CapabilityBoundingSet': '',
                   'NoNewPrivileges': 'yes', 'ProtectSystem': 'strict', 'ProtectHome': 'yes', 'PrivateTmp': 'yes',
                   'DevicePolicy': 'closed', 'DeviceAllow': '/dev/net/tun rw', 'RestrictNamespaces': 'yes',
                   'MemoryDenyWriteExecute': 'yes', 'SystemCallArchitectures': 'native'}.items():
    assert service['Service'][key] == [value], key
assert service['Install']['WantedBy'] == ['multi-user.target']

for name in ('00-arche-tunnel-ether.network', '00-arche-tunnel-wlan.network'):
    network = ini(name)
    for key, value in {'DHCP': 'ipv4', 'LinkLocalAddressing': 'no', 'IPv6AcceptRA': 'no', 'LLMNR': 'no',
                       'MulticastDNS': 'no', 'DNSDefaultRoute': 'no'}.items():
        assert network['Network'][key] == [value], (name, key)
    for key, value in {'Anonymize': 'yes', 'ClientIdentifier': 'mac', 'SendHostname': 'no', 'UseDNS': 'no',
                       'UseDomains': 'no', 'UseNTP': 'no', 'UseHostname': 'no', 'UseTimezone': 'no'}.items():
        assert network['DHCPv4'][key] == [value], (name, key)
    assert 'Address' not in network['Network'] and 'DNS' not in network['Network']
assert ini('00-arche-tunnel-ether.network')['Match'] == {'Type': ['ether'], 'Kind': ['!*'], 'WLANInterfaceType': ['!*']}
assert ini('00-arche-tunnel-wlan.network')['Match'] == {'WLANInterfaceType': ['station']}
assert ini('00-arche-tunnel-ether.link')['Link']['MACAddressPolicy'] == ['random']
xray0 = ini('00-arche-tunnel-xray0.network')
assert xray0['Link'] == {'RequiredForOnline': ['yes']}, 'network-online.target waits for the tunnel only'
assert xray0['Network']['IgnoreCarrierLoss'] == ['yes'] and xray0['Network']['ConfigureWithoutCarrier'] == ['yes']
assert xray0['Match'] == {'Name': ['xray0']} and xray0['Network']['Address'] == ['198.18.0.1/30']
assert xray0['Route'] == {'Destination': ['0.0.0.0/0'], 'Table': ['7353']}
assert xray0['RoutingPolicyRule'] == {'User': ['xray', 'xray'], 'Table': ['main', 'main', '7353'], 'Type': ['unreachable'],
                                     'Priority': ['7350', '7351', '7352', '7353'], 'SuppressPrefixLength': ['0']}
assert re.findall(r'\[RoutingPolicyRule\]\n((?:\w+=.*\n)+)', (PACKAGE / '00-arche-tunnel-xray0.network').read_text()) == [
    'User=xray\nTable=main\nPriority=7350\n', 'User=xray\nType=unreachable\nPriority=7351\n',
    'Table=main\nSuppressPrefixLength=0\nPriority=7352\n', 'Table=7353\nPriority=7353\n']
resolved = ini('resolved.conf')['Resolve']
assert resolved == {'DNS': ['1.1.1.1#cloudflare-dns.com 9.9.9.9#dns.quad9.net'], 'DNSOverTLS': ['yes'],
                    'Domains': ['~.'], 'FallbackDNS': [''], 'LLMNR': ['no'], 'MulticastDNS': ['no']}
time_sync = ini('timesyncd.conf')['Time']
assert time_sync['FallbackNTP'] == [''] and all(re.fullmatch(r'[0-9.]+', host) for host in time_sync['NTP'][0].split())
iwd = ini('iwd-main.conf')
assert iwd['General'] == {'EnableNetworkConfiguration': ['false'], 'AddressRandomization': ['once'],
                          'AddressRandomizationRange': ['full']}
assert iwd['Network'] == {'EnableIPv6': ['false'], 'NameResolvingService': ['none']}
assert ini('iwd.service.conf')['Service'] == {'ConfigurationDirectory': [''],
                                              'Environment': ['CONFIGURATION_DIRECTORY=/usr/lib/arche-tunnel/iwd']}
# Containers cannot open AF_XDP sockets, which send below nftables, not with 32-bit system calls or io_uring either.
assert ini('containers.conf') == {'Service': {
    'RestrictAddressFamilies': ['~AF_XDP'], 'SystemCallArchitectures': ['native'], 'SystemCallFilter': ['~io_uring_setup'],
    'SystemCallErrorNumber': ['EPERM']}}
for service_name in ('docker', 'containerd'):
    assert tunnel.MANAGED_LINKS[f'etc/systemd/system/{service_name}.service.d/arche-tunnel.conf'] == tunnel.SHARE / 'containers.conf'
# Another network manager, which some desktops bring, does not start while the tunnel is on.
assert ini('other-managers.conf') == {'Unit': {'ConditionPathExists': ['!/etc/arche-tunnel']}}
for unit in ('NetworkManager', 'NetworkManager-wait-online', 'dhcpcd', 'dhcpcd@', 'dhclient@', 'connman', 'netctl@', 'netctl-auto@', 'ead',
             'wpa_supplicant', 'wpa_supplicant@', 'wpa_supplicant-nl80211@', 'wpa_supplicant-wired@'):
    assert tunnel.MANAGED_LINKS[f'etc/systemd/system/{unit}.service.d/arche-tunnel.conf'] == tunnel.SHARE / 'other-managers.conf'
sysctl = dict(line.split(' = ') for line in (PACKAGE / 'sysctl.conf').read_text().splitlines()
              if line and not line.startswith('#'))
assert sysctl == {
    'net.ipv6.conf.all.disable_ipv6': '1', 'net.ipv6.conf.default.disable_ipv6': '1', 'net.ipv6.conf.lo.disable_ipv6': '0',
    # No ARP answers for the tunnel or bridge addresses, or to strangers off the subnet.
    'net.ipv4.conf.all.arp_ignore': '2', 'net.ipv4.conf.default.arp_ignore': '2',
    'net.ipv4.conf.all.arp_announce': '2', 'net.ipv4.conf.default.arp_announce': '2'}, sysctl

# Every file "set" links to is installed by the package.
installed = {
    '/usr/lib/arche-tunnel/network/' + name: name for name in
    ('00-arche-tunnel-ether.link', '00-arche-tunnel-ether.network', '00-arche-tunnel-wlan.network', '00-arche-tunnel-xray0.netdev',
     '00-arche-tunnel-xray0.network')}
installed.update({'/usr/lib/arche-tunnel/resolved.conf': 'resolved.conf', '/usr/lib/arche-tunnel/timesyncd.conf': 'timesyncd.conf',
                  '/usr/lib/arche-tunnel/sysctl.conf': 'sysctl.conf', '/usr/lib/arche-tunnel/iwd.service.conf': 'iwd.service.conf',
                  '/usr/lib/arche-tunnel/containers.conf': 'containers.conf',
                  '/usr/lib/arche-tunnel/other-managers.conf': 'other-managers.conf',
                  '/usr/lib/systemd/system/arche-tunnel.service': 'arche-tunnel.service'})
assert {str(target) for target in tunnel.MANAGED_LINKS.values()} == set(installed)


lock_directory = tempfile.TemporaryDirectory()
tunnel.LOCK = Path(lock_directory.name) / 'lock'
tunnel.STOPPED = Path(lock_directory.name) / 'stopped'
tunnel.SYSTEM_UNITS = Path(lock_directory.name) / 'system'
tunnel.ADDRESSES = Path(lock_directory.name) / 'addresses'
tunnel.ADDRESSES_LOCK = Path(lock_directory.name) / 'addresses.lock'
tunnel.CARDS = Path(lock_directory.name) / 'net'
tunnel.CARDS.mkdir()


def run_cli(*argv, stdin=''):
    out, err = io.StringIO(), io.StringIO()
    with patch('sys.stdin', io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
        try:
            code = tunnel.main(list(argv))
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


# The link is never taken from the command line, where every user can read it.
for command in ('set', 'check'):
    code, out, err = run_cli(command, BASE)
    assert code == 2 and 'not as an argument' in err and UUID not in out + err
code, out, err = run_cli('check', '-', stdin=BASE + '\n')
assert code == 0 and out == '203.0.113.7:443 (VLESS REALITY, cover site www.example.com)\n'
code, out, err = run_cli('check', '-', stdin=link(security='tls'))
assert code == 2 and 'REALITY' in err

# "set" and "off" on a scratch root: modes, owners, links, and a clean removal.
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    (root / 'etc').mkdir()
    (root / 'etc/passwd').write_text('root:x:0:0::/root:/bin/bash\nsystemd-network:x:976:976::/:/usr/bin/nologin\n'
                                     'xray:x:968:968:Xray tunnel:/:/usr/bin/nologin\n')
    (root / 'etc/group').write_text('root:x:0:root\nxray:x:968:\n')
    for target, name in installed.items():
        (root / target.lstrip('/')).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PACKAGE / name, root / target.lstrip('/'))
    code, out, err = run_cli('set', '--root', directory, '-', stdin=BASE)
    assert code == 0 and 'next boot' in out and UUID not in out + err, err
    config_file, rules_file = root / tunnel.XRAY_CONFIG, root / tunnel.KILL_SWITCH
    assert config_file.stat().st_mode & 0o777 == 0o640 and config_file.parent.stat().st_mode & 0o777 == 0o750
    assert rules_file.stat().st_mode & 0o777 == 0o600 and rules_file.parent.stat().st_mode & 0o777 == 0o700
    if os.geteuid() == 0:
        assert (config_file.stat().st_uid, config_file.stat().st_gid) == (0, 968)
        assert (config_file.parent.stat().st_uid, config_file.parent.stat().st_gid) == (0, 968)
        assert (rules_file.stat().st_uid, rules_file.stat().st_gid) == (0, 0)
    assert json.loads(config_file.read_text()) == tunnel.xray_config(server)
    # The mark that lets packets out is random, and the same in every rule.
    mark = tunnel.packet_mark(root)
    assert re.fullmatch('0x[0-9a-f]{8} [1-7][0-9a-f]{3}:[0-9a-f]{3}0', ' '.join(mark)) and rules_file.read_text() == tunnel.kill_switch(server, 968, 976, mark)
    for path, target in tunnel.MANAGED_LINKS.items():
        assert os.readlink(root / path) == str(target), path
    assert not list(root.rglob('.arche-tunnel-*')), 'no temporary files left behind'
    code, out, err = run_cli('set', '--root', directory, '-', stdin=BASE.replace('203.0.113.7', '198.51.100.9'))
    assert code == 0 and '198.51.100.9' in rules_file.read_text() and '203.0.113.7' not in rules_file.read_text()
    code, out, err = run_cli('set', '--root', directory, '-', stdin=link(type='ws'))
    assert code == 2 and '198.51.100.9' in rules_file.read_text(), 'an invalid link changes nothing'
    # The stored configuration gives back the same server, validated like a link.
    second = tunnel.parse_link(BASE.replace('203.0.113.7', '198.51.100.9'))
    assert tunnel.stored_server(root) == second
    # The installer copies the tunnel of the live system to the new one.
    with patch.object(tunnel, 'stored_server', return_value=server) as stored, patch('os.geteuid', return_value=0), \
            patch.object(tunnel, 'nft_check'), patch('os.chown'):
        assert run_cli('set', '--stored')[0] != 0 and not stored.called
        code, out, err = run_cli('set', '--stored', '--root', directory)
        assert code == 0 and UUID not in out + err and stored.call_args[0] == (Path('/'),)
    assert tunnel.stored_server(root) == server
    with patch('os.geteuid', return_value=1):
        tunnel.configure(root, second)
    rich = tunnel.parse_link(f'vless://{UUID}@198.51.100.9:8443?security=reality&sni=www.example.com&fp=ios'
                             f'&pbk={PBK}&sid=0123abcd&spx=%2Fsearch%3Fq%3D1%26a%3Db&flow=xtls-rprx-vision&pqv={PQV}')
    with patch('os.geteuid', return_value=1):
        tunnel.configure(root, rich)
    assert tunnel.stored_server(root) == rich
    tunnel.configure(root, second)
    # Regenerating unchanged settings writes nothing.
    before = {path: path.stat().st_mtime_ns for path in (config_file, rules_file)}
    assert tunnel.configure(root, second) is False
    assert before == {path: path.stat().st_mtime_ns for path in (config_file, rules_file)}
    # It changes at boot, and only then: live connections keep it over an upgrade.
    marks = [tunnel.packet_mark(root)]
    for renew in (False, True, True, False):
        tunnel.configure(root, second, renew_mark=renew)
        marks.append(tunnel.packet_mark(root))
        assert rules_file.read_text() == tunnel.kill_switch(second, 968, 976, marks[-1])
    assert marks[0] == marks[1] != marks[2] != marks[3] == marks[4], marks
    # A stored configuration that was edited to something a link could not say is refused.
    original = config_file.read_text()
    # The error names the field and never repeats the value.
    reality = lambda c: c['outbounds'][0]['streamSettings']['realitySettings']  # noqa: E731
    for edit, field in ((lambda c: c['outbounds'][0]['settings'].update(address='vpn.bad.example'), 'server address'),
                        (lambda c: c['outbounds'][0]['settings'].update(address='127.0.0.1'), 'server address'),
                        (lambda c: c['outbounds'][0]['settings'].update(address=['bad']), 'address'),
                        (lambda c: c['outbounds'][0]['settings'].update(port='bad'), 'port'),
                        (lambda c: c['outbounds'][0]['settings'].update(id='bad'), 'user ID'),
                        (lambda c: c['outbounds'][0]['settings'].update(id=['bad']), 'id'),
                        (lambda c: c['outbounds'][0]['settings'].update(flow='bad'), 'flow'),
                        (lambda c: reality(c).update(fingerprint='bad'), 'fp'),
                        (lambda c: reality(c).update(serverName='bad'), 'sni'),
                        (lambda c: reality(c).update(password='bad'), 'pbk'),
                        (lambda c: reality(c).update(shortId='bad'), 'sid'),
                        (lambda c: reality(c).update(spiderX='bad'), 'spx'),
                        (lambda c: reality(c).update(mldsa65Verify='bad'), 'pqv'),
                        (lambda c: reality(c).pop('password'), 'password is missing'),
                        (lambda c: c['outbounds'].clear(), 'structure')):
        damaged = json.loads(original)
        edit(damaged)
        config_file.write_text(json.dumps(damaged))
        try:
            tunnel.stored_server(root)
            raise AssertionError(damaged)
        except (LookupError, ValueError, TypeError) as error:
            reason = tunnel.damage(error)
            assert field in reason and 'bad' not in reason and '127.0.0.1' not in reason, (field, reason)
    config_file.write_text('{')
    try:
        tunnel.stored_server(root)
        raise AssertionError('truncated JSON accepted')
    except ValueError as error:
        assert tunnel.damage(error) == '/etc/xray/arche.json is not valid JSON'
    config_file.write_text(original)
    assert tunnel.configured(root)
    code, out, err = run_cli('off', '--root', directory)
    assert code == 0
    for path in [*tunnel.MANAGED_LINKS, tunnel.XRAY_CONFIG, tunnel.KILL_SWITCH, tunnel.KILL_SWITCH.parent]:
        assert not (root / path).exists() and not (root / path).is_symlink(), path
    assert not tunnel.configured(root)
    # Any single trace of a configuration counts, including a dangling link.
    for path in (tunnel.XRAY_CONFIG, 'etc/systemd/network/00-arche-tunnel-xray0.network', tunnel.KILL_SWITCH):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).symlink_to('/nonexistent')
        assert tunnel.configured(root), path
        (root / path).unlink()
    # systemd-networkd would use a file that comes before the ones of the tunnel, with the host name: refused.
    for name, refused in (('0-lan.network', True), ('00-LAN.network', True), ('00-wired.network', False), ('10-lan.network', False)):
        early = root / 'etc/systemd/network' / name
        early.parent.mkdir(parents=True, exist_ok=True)
        early.write_text('[Match]\nType=ether\n')
        code, out, err = run_cli('set', '--root', directory, '-', stdin=BASE)
        assert (code == f'arche-tunnel: /etc/systemd/network/{name} comes before the network files of the tunnel and would override '
                'them. Rename it, for example to 50-LAN.network.'.replace('LAN', name[-11:-8])) == refused, code
        assert tunnel.configured(root) != refused
        early.write_text('')  # turns off a packaged file of that name
        assert run_cli('set', '--root', directory, '-', stdin=BASE)[0] == 0
        early.unlink()
        assert run_cli('off', '--root', directory)[0] == 0
    # Files that arche-tunnel did not create do not stop "off", and stay; its own temporary files go.
    assert run_cli('set', '--root', directory, '-', stdin=BASE)[0] == 0
    extra, partial = root / 'etc/arche-tunnel/notes.txt', root / 'etc/arche-tunnel/.arche-tunnel-x1y2z3'
    extra.write_text('mine')
    partial.write_text('table inet')
    code, out, err = run_cli('off', '--root', directory)
    assert code == 0 and 'etc/arche-tunnel' in err and extra.read_text() == 'mine' and not partial.exists()
    assert not tunnel.configured(root), 'what is left does not count as a tunnel'
    # "off" interrupted before every step: nothing passes and the computer counts as configured until the
    # rules file is gone, the tables go after it, and another "off" finishes.
    live = {name: root / getattr(tunnel, name) for name in ('XRAY_CONFIG', 'KILL_SWITCH')}
    links = {str(root / path): target for path, target in tunnel.MANAGED_LINKS.items()}
    def machine(systemd, reset):
        """Patch everything of "set" and "off" that would touch this computer."""
        stack = ExitStack()
        for item in (*systemd.patches(), patch.object(tunnel, 'require_root'), patch.object(tunnel, 'renew_addresses', reset),
                     patch.object(tunnel, 'restore_addresses', reset),
                     patch.object(tunnel, 'uids', return_value=(968, 976)), patch.object(tunnel, 'packet_mark', return_value=(7, 9)),
                     patch.object(tunnel, 'unlimited_containers', return_value=False), patch.object(tunnel, 'MANAGED_LINKS', links),
                     patch.object(tunnel, 'XRAY_CONFIG', live['XRAY_CONFIG']), patch.object(tunnel, 'KILL_SWITCH', live['KILL_SWITCH']),
                     patch.object(Path, 'write_text', return_value=2)):
            stack.enter_context(item)
        return stack

    # Enabled like this, an instance of a template is found as well.
    others = {'NetworkManager.service', 'wpa_supplicant-wired@eth0.service'}
    wants = tunnel.SYSTEM_UNITS / 'multi-user.target.wants'
    wants.mkdir(parents=True)
    for unit in (*others, 'sshd.service'):
        (wants / unit).symlink_to('/nonexistent')
    normal = {'systemd-networkd.service', 'systemd-resolved.service', 'systemd-timesyncd.service', *Systemd.SOCKETS}
    for command in ('set', 'off'):
        for stop_at in range(1, 100):
            assert run_cli('set', '--root', directory, '-', stdin=BASE)[0] == 0
            tunnel.STOPPED.unlink(missing_ok=True)
            systemd = Systemd(enabled=('systemd-networkd.service', 'systemd-resolved.service', 'systemd-timesyncd.service'))
            systemd.active |= others if command == 'set' else set()
            tables, steps = 'loaded', 0

            def step(what):
                global steps
                steps += 1
                if steps == stop_at:
                    raise KeyboardInterrupt

            def load(text):
                global tables
                step('nft')
                tables = 'none' if 'policy drop' not in text else 'blocked' if 'skuid' not in text else 'loaded'

            systemd.before = step
            arguments, stdin = (['set', '-'], BASE) if command == 'set' else (['off'], '')
            with machine(systemd, lambda: (step('reset'), [])[1]), patch.object(tunnel, 'load_rules', load), \
                    patch.object(tunnel, 'configure'), patch.object(tunnel, 'apply_sysctls'):
                try:
                    assert run_cli(*arguments, stdin=stdin)[0] == 0
                    break
                except KeyboardInterrupt:
                    assert tables != 'none' or not tunnel.configured(Path('/')), stop_at
                    if command == 'set':
                        assert tables == 'loaded', stop_at
                    elif not systemd.active >= normal - {'systemd-timesyncd.service'}:
                        assert tables == 'blocked' or not tunnel.configured(Path('/')), stop_at
                    # nftables.service would load the file now.
                    if tables == 'blocked' and rules_file.exists():
                        assert rules_file.read_text() in (tunnel.BLOCK_ALL, tunnel.kill_switch(server, 968, 976, mark)), stop_at
                stop_at = 0
                assert run_cli(*arguments, stdin=stdin)[0] == 0
                # The sockets that listened before the first run listen again, and the enabled services run.
                assert systemd.active >= normal and not tunnel.STOPPED.exists(), (command, steps, systemd.active)
                if command == 'off':
                    assert tables == 'none' and not tunnel.configured(Path('/')) and others <= systemd.active and 'sshd.service' not in systemd.active
                else:
                    assert tables == 'loaded' and not others & systemd.active
        assert 8 < steps < 60, steps
    # An interface that keeps the address it had with the tunnel stays down.
    assert run_cli('set', '--root', directory, '-', stdin=BASE)[0] == 0
    with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'active', return_value=True), \
            patch.object(tunnel, 'run') as run, patch.object(tunnel, 'load_rules'), \
            patch.object(tunnel, 'restore_addresses', return_value=['eth7']), \
            patch.object(tunnel, 'MANAGED_LINKS', links), patch.object(tunnel, 'XRAY_CONFIG', live['XRAY_CONFIG']), \
            patch.object(tunnel, 'KILL_SWITCH', live['KILL_SWITCH']), patch.object(Path, 'write_text', return_value=2):
        run.return_value = subprocess.CompletedProcess([], 0, '')
        code, out, err = run_cli('off')
        assert code == 0 and 'eth7' in out and 'Restart the computer' in out
        assert not [args for args in run.call_args_list if args.args[:2] == ('systemctl', 'start')]
        assert any(args.args[:3] == ('systemctl', 'mask', '--runtime') for args in run.call_args_list)
    tunnel.STOPPED.unlink()
    # systemctl stops nothing at all if one of several units does not exist, such as iwd on a computer without
    # Wi-Fi: it is left out. A stop that a program cancels is repeated. When the services do not stop, everything
    # stays blocked.
    for command in (('set', '-'), ('off',)):
        for busy in (0, 3, 1000):
            assert run_cli('set', '--root', directory, '-', stdin=BASE)[0] == 0
            systemd = Systemd(missing=('iwd.service',))
            systemd.busy = busy
            reset, loaded = [], []
            with machine(systemd, lambda: reset.append(1) or []), \
                    patch.object(tunnel, 'load_rules', loaded.append), patch.object(tunnel, 'configure'), patch.object(tunnel, 'apply_sysctls'), \
                    patch.object(tunnel, 'kill_switch_state', lambda server: bool(loaded)):
                code, out, err = run_cli(*command, stdin=BASE)
            if busy == 1000:
                assert code == ('arche-tunnel: cannot stop the network services.\nThe kill switch still blocks everything outside the '
                                f'tunnel. Run "arche-tunnel {command[0]}" again.') and not reset and len(loaded) == 1, (code, err)
            else:
                assert not code and reset and set(Systemd.SOCKETS) <= systemd.active, (code, err)
            assert run_cli('off', '--root', directory)[0] == 0
    # "off --offline" only removes files, so it refuses to run where the rules are loaded, but not in a chroot.
    for chroot, tables, refused in ((False, {('inet', tunnel.TABLE)}, True), (False, set(), False), (True, {('inet', tunnel.TABLE)}, False)):
        with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'in_chroot', return_value=chroot), \
                patch.object(tunnel, 'loaded_tables', return_value=tables), patch.object(tunnel, 'unconfigure') as unconfigure, \
                patch.object(tunnel, 'forget') as forget:
            code, out, err = run_cli('off', '--offline')
        assert (unconfigure.called, forget.called) == (not refused, not refused) and ('Nothing changed' in str(code)) == refused, (code, out)
    # Only what is true: without systemd-networkd there is no network, and "off" does not say that there is.
    systemd = Systemd()
    systemd.broken = {'systemd-networkd.service'}
    with machine(systemd, list), patch.object(tunnel, 'load_rules'):
        code, out, err = run_cli('off')
        assert code == ('Tunnel off, but systemd-networkd.service did not start, so the network may not work. Run "arche-tunnel off" '
                        'again or restart the computer. When the network works, traffic goes out directly.') and not out, (code, out)
        systemd.broken.clear()
        code, out, err = run_cli('off')
        assert code == 0 and out.startswith('Tunnel off. Traffic now goes out directly') and set(Systemd.SOCKETS) <= systemd.active
    # A network manager that cannot start, such as one for a card that is not there, is started once without waiting
    # and does not count as a failure.
    systemd = Systemd()
    systemd.broken = {'wpa_supplicant-wired@eth0.service'}
    with machine(systemd, list), patch.object(tunnel, 'load_rules'), patch.object(tunnel, 'run', side_effect=systemd.run) as run:
        assert run_cli('off')[0] == 0
    assert [args.args for args in run.call_args_list if 'wpa_supplicant-wired@eth0.service' in args.args and args.args[1] != 'show'] == [
        ('systemctl', 'start', '--no-block', 'NetworkManager.service', 'wpa_supplicant-wired@eth0.service')]
    # After a boot that blocked everything: the sockets failed with their services, and "set" starts all of them again.
    systemd = Systemd(enabled=('systemd-networkd.service', 'systemd-resolved.service', 'systemd-timesyncd.service', 'iwd.service'))
    systemd.active = set(Systemd.SOCKETS)  # listed as "failed"
    with machine(systemd, list), patch.object(tunnel, 'load_rules'), patch.object(tunnel, 'configure'), \
            patch.object(tunnel, 'apply_sysctls'):
        assert run_cli('set', '-', stdin=BASE)[0] == 0
    assert systemd.active >= {*normal, 'iwd.service', 'arche-tunnel.service'}, systemd.active
    extra.unlink()
    # A missing packaged file stops "set" before anything is written.
    (root / 'usr/lib/arche-tunnel/sysctl.conf').unlink()
    code, out, err = run_cli('set', '--root', directory, '-', stdin=BASE)
    assert code and not config_file.exists() and not rules_file.exists()

# Boot: a damaged configuration loads rules that block everything and fails the
# unit, so the network services do not start; a good one is regenerated and loaded.
loaded, commands = [], []
with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configured', return_value=True), \
        patch.object(tunnel, 'uids', return_value=(968, 976)), patch.object(tunnel, 'load_rules', loaded.append), \
        patch.object(tunnel, 'run', side_effect=lambda *command, **kwargs: commands.append(command)), \
        patch.object(tunnel, 'stored_server', side_effect=ValueError('bad json')):
    with patch.object(tunnel, 'write_file') as write:
        assert run_cli('apply', '--boot')[0] == 1
        write.assert_called_once_with(Path('/etc/arche-tunnel/kill-switch.nft'), tunnel.BLOCK_ALL, 0o600)
    assert loaded == [tunnel.BLOCK_ALL] and not commands
    loaded.clear()
    assert run_cli('apply')[0] == 1 and not loaded, 'after an upgrade the loaded rules stay'
with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configured', return_value=True), \
        patch.object(tunnel, 'stored_server', return_value=server), patch.object(tunnel, 'configure', return_value=True) as configure, \
        patch.object(tunnel, 'uids', return_value=(968, 976)), patch.object(tunnel, 'packet_mark', return_value=(7, 9)), \
        patch.object(tunnel, 'load_rules', loaded.append), patch.object(tunnel, 'listed', return_value=[]) as listed, \
        patch.object(tunnel, 'run', side_effect=lambda *command, **kwargs: commands.append(command)):
    # "set" was interrupted before it stopped the network services.
    listed.return_value = ['systemd-networkd.service']
    code, _, err = run_cli('apply', '--boot')
    assert code == 1 and err == 'arche-tunnel: "arche-tunnel set" or "arche-tunnel off" did not finish; blocking all network traffic. Run it again.\n', err
    assert not commands and loaded == [tunnel.kill_switch(server, 968, 976, (7, 9), local=False)] and not tunnel.ADDRESSES.exists()
    listed.return_value = []
    loaded.clear()
    configure.reset_mock()
    assert run_cli('apply', '--boot')[0] == 0
    configure.assert_called_once_with(Path('/'), server, renew_mark=True)
    # Closed rules first, until no card has an old address.
    assert commands == [('nft', '-f', '/etc/arche-tunnel/kill-switch.nft')] and loaded == [tunnel.kill_switch(server, 968, 976, (7, 9), local=False)]
    assert tunnel.ADDRESSES.read_text() == 'ready\n'
    commands.clear()
    # A disk that cannot be written at boot: the rules on it are loaded as they are.
    configure.side_effect = [OSError(28, 'No space left on device'), False]
    assert run_cli('apply', '--boot')[0] == 0 and configure.call_args == call(Path('/'), server)
    assert commands == [('nft', '-f', '/etc/arche-tunnel/kill-switch.nft')]
    configure.side_effect = None
    commands.clear()
    with patch.object(tunnel, 'xray_replaced', return_value=False), patch.object(tunnel, 'in_chroot', return_value=True):
        assert run_cli('apply')[0] == 0 and not commands, 'a chroot never touches the live rules'
    # Xray restarts when its configuration changed or its package was upgraded.
    for changed, replaced in ((True, False), (False, True), (False, False)):
        commands.clear()
        configure.return_value = changed
        with patch.object(tunnel, 'in_chroot', return_value=False), patch.object(tunnel, 'xray_replaced', return_value=replaced), \
                patch.object(tunnel, 'loaded_tables', return_value={('inet', 'arche_tunnel')}), \
                patch.object(tunnel, 'active', side_effect=lambda unit: unit == 'docker.service'):
            code, out, err = run_cli('apply')
            assert code == 0 and 'systemctl restart docker"' in out
        assert (commands[-1] == ('systemctl', 'try-restart', 'arche-tunnel.service')) == (changed or replaced)
        del commands[3:]
    commands.append(('systemctl', 'try-restart', 'arche-tunnel.service'))
    assert commands == [('nft', '-f', '/etc/arche-tunnel/kill-switch.nft'), ('systemctl', 'daemon-reload'),
                        ('/usr/lib/systemd/systemd-sysctl', '/etc/sysctl.d/99-arche-tunnel.conf'),
                        ('systemctl', 'try-restart', 'arche-tunnel.service')]
# A program whose file was replaced, as pacman does it.
with tempfile.TemporaryDirectory() as directory:
    program = Path(directory, 'xray')
    for replace in (False, True):
        shutil.copy(shutil.which('sleep'), program)
        process = subprocess.Popen([program, '60'])
        try:
            if replace:
                shutil.copy(program, Path(directory, 'new'))
                os.replace(Path(directory, 'new'), program)
            while not os.readlink(f'/proc/{process.pid}/exe').removesuffix(' (deleted)').endswith('/xray'):
                pass
            with patch.object(tunnel, 'run', return_value=subprocess.CompletedProcess([], 0, f'{process.pid}\n')):
                assert tunnel.xray_replaced() == replace
        finally:
            process.kill()
            process.wait()
    with patch.object(tunnel, 'run', return_value=subprocess.CompletedProcess([], 0, '0\n')):
        assert tunnel.xray_replaced() is False
with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configured', return_value=False), \
        patch.object(tunnel, 'run') as run:
    assert run_cli('apply', '--boot')[0] == 0 and not run.called, 'no tunnel: nothing loads'
# The network services refuse to start while a tunnel is configured without the kill switch.
for is_configured, state, expected in ((False, False, 0), (True, True, 0), (True, False, 1)):
    with patch.object(tunnel, 'configured', return_value=is_configured), \
            patch.object(tunnel, 'kill_switch_state', return_value=state):
        with patch.object(tunnel, 'blocks_everything', return_value=False):
            assert run_cli('guard', 'systemd-resolved')[0] == expected
            # iwd only with the settings of the tunnel.
            for settings, refused in (('/etc/iwd', is_configured), ('/usr/lib/arche-tunnel/iwd', False)):
                with patch.dict(os.environ, CONFIGURATION_DIRECTORY=settings):
                    assert run_cli('guard', 'iwd')[0] == int(expected or refused)
        # And pacman does not remove the package while the tunnel is on.
        assert run_cli('removal-check')[0] == int(is_configured)
# Status: from the rules that are loaded, also when they are for another server or the configuration is damaged.
for stored, blocked, state, expected, code in (
        (server, False, lambda wanted: True, 'ACTIVE', 1), (None, True, lambda wanted: True, 'BLOCKING EVERYTHING', 2),
        (server, True, lambda wanted: wanted is None, 'BLOCKING EVERYTHING', 2), (None, False, lambda wanted: True, 'ACTIVE', 2),
        (server, False, lambda wanted: wanted is None, 'ACTIVE', 2), (server, False, lambda wanted: False, 'NOT ACTIVE', 2)):
    with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configured_server', return_value=stored), \
            patch.object(tunnel, 'loaded_tables', return_value={('inet', 'arche_tunnel')}), patch.object(tunnel, 'active', return_value=False), \
            patch.object(tunnel, 'blocks_everything', return_value=blocked), patch.object(tunnel, 'kill_switch_state', state), \
            patch.object(tunnel, 'MANAGED_LINKS', {}), patch.object(tunnel, 'XRAY_CONFIG', '/'), patch.object(tunnel, 'KILL_SWITCH', '/'):
        result, out, err = run_cli('status')
        assert result == code and out.startswith(f'Kill switch: {expected}.'), (stored, blocked, out)
        assert ('Nothing gets through' in out) == (expected == 'ACTIVE'), 'true only behind the kill switch'
        assert ('does not match the configuration' in out) == (expected == 'ACTIVE' and code == 2), out
# It warns about every network manager that runs, also instances of templates.
for unit, warns in (('dhcpcd@eth0.service', True), ('wpa_supplicant-wired@eth0.service', True), ('NetworkManager.service', True),
                    ('NetworkManager-wait-online.service', False), ('sshd.service', False)):
    systemd = Systemd()
    systemd.active.add(unit)
    with systemd.patches()[0], patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configured_server', return_value=server), \
            patch.object(tunnel, 'loaded_tables', return_value={('inet', 'arche_tunnel')}), patch.object(tunnel, 'active', return_value=False), \
            patch.object(tunnel, 'blocks_everything', return_value=False), patch.object(tunnel, 'kill_switch_state', return_value=True):
        assert (f'{unit} running' in run_cli('status')[1]) == warns, unit
# A running Xray is no proof of a connection, and a kernel without IPv6 is not "ON".
for carrier, ipv6, code, lines in (('1\n', None, 0, ('Xray is running (xray0, arche-tunnel.service). This does not show whether the server answers;',
                                                     '"arche-tunnel test"', 'IPv6:        not in this kernel\n')),
                                   ('1\n', '1\n', 0, ('IPv6:        off on physical interfaces\n',)), ('1\n', '0\n', 0, ('IPv6:        ON\n',)),
                                   ('0\n', '1\n', 1, ('Tunnel:      DOWN: Xray is not running',))):
    files = {Path('/sys/class/net/xray0/carrier'): carrier, tunnel.IPV6_OFF: ipv6}
    with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configured_server', return_value=server), \
            patch.object(tunnel, 'loaded_tables', return_value={('inet', 'arche_tunnel')}), patch.object(tunnel, 'active', return_value=True), \
            patch.object(tunnel, 'running_managers', return_value=[]), patch.object(tunnel, 'unlimited_containers', return_value=False), \
            patch.object(tunnel, 'blocks_everything', return_value=False), patch.object(tunnel, 'kill_switch_state', return_value=True), \
            patch.object(tunnel, '_read', side_effect=files.get), patch.object(Path, 'exists', return_value=True), \
            patch.object(Path, 'read_text', return_value=''):
        result, out, err = run_cli('status')
        assert result == code and all(line in out for line in lines), (result, out)
# "set" that fails before the rules load changes nothing about the connection, and says so.
for loaded_before in (False, True):
    with patch.object(tunnel, 'require_root'), patch.object(tunnel, 'configure'), patch.object(tunnel, 'uids', return_value=(968, 976)), \
            patch.object(tunnel, 'packet_mark', return_value=(7, 9)), patch.object(tunnel, 'run') as run, \
            patch.object(tunnel, 'load_rules', side_effect=SystemExit('arche-tunnel: the kill switch did not load:\nError')), \
            patch.object(tunnel, 'kill_switch_state', return_value=loaded_before):
        code, out, err = run_cli('set', '-', stdin=BASE)
        assert code == ('arche-tunnel: the kill switch did not load:\nError\n' + (
            'The kill switch still blocks everything outside the tunnel. Run "arche-tunnel set" again.' if loaded_before else
            'The tunnel is NOT on. Traffic goes out directly.')) and not run.called



# No address that a card had without the tunnel is ever used with it, and the other way around.
class Computer:
    """Network cards, rules, udev and systemd-networkd around the real "set", "off", "apply", "guard" and "address"."""
    def __init__(self, cards):
        self.cards = {}
        self.direct, self.tunneled = set(), set()
        self.tables, self.configured, self.networkd, self.marked = 'none', False, False, set()
        self.settings, self.named = 'own', set()  # of systemd-networkd, and the addresses that used the tunnel with the host name
        self.steps, self.stop_at = 0, 0
        for name, card in cards.items():
            self.plug(name, card)

    def write(self, name):
        directory = tunnel.CARDS / name
        directory.mkdir(exist_ok=True)
        (directory / 'device').mkdir(exist_ok=True)
        card = self.cards[name]
        for key, value in (('type', '1'), ('address', card['address']), ('flags', hex(0x1002 | card['up']))):
            with open(directory / key, 'w') as file:
                file.write(value + '\n')

    def plug(self, name, card):
        """Also what a start of the computer does for each card; "link" is the address that a .link file sets."""
        self.cards[name] = {**card, 'address': card.get('link') or card['factory'], 'up': 0}
        self.write(name)
        self.udev(name, 'add')
        self.bring_up()

    def udev(self, name, action):
        self.marked.discard(name)
        if self.configured:
            with patch.dict(os.environ, ACTION=action):
                if run_cli('address', name)[0]:
                    self.marked.add(name)

    def bring_up(self):
        if self.networkd:
            for name, card in self.cards.items():
                card['up'] = int(card['up'] or name not in self.marked)
                self.write(name)
        self.look()

    def look(self):
        """What the network sees now."""
        for card in self.cards.values():
            if card['up'] and self.tables == 'none':
                self.direct.add(card['address'])
            elif card['up'] and self.tables == 'loaded':
                self.tunneled.add(card['address'])
                if self.networkd and self.settings == 'own':
                    self.named.add(card['address'])

    def step(self):
        self.steps += 1
        if self.steps == self.stop_at:
            raise KeyboardInterrupt

    def load(self, text):
        self.step()
        self.tables = ('none' if 'policy drop' not in text else 'blocked' if 'skuid' not in text
                       else 'loaded' if 'udp dport 67' in text else 'quiet')
        self.look()

    def configure(self, *args, **kwargs):
        self.step()
        self.configured = True

    def unconfigure(self, root):
        self.step()
        self.configured = False

    def run(self, *command, **kwargs):
        self.step()
        code, out = 0, ''
        if command[:3] == ('ip', 'link', 'set'):
            card = self.cards[command[4]]
            if command[5] == 'down':
                card['up'] = 0
            elif card.get('refuses') or card['up']:
                code = 2
            else:
                card['address'] = command[6]
            self.write(command[4])
        elif command[0] == 'nft':
            self.load(tunnel.kill_switch(server, 968, 976, MARK))
        elif command[:2] == ('udevadm', 'trigger'):
            names = [Path(command[-1]).name] if command[-1].startswith('/') else sorted(self.marked)
            if '--dry-run' in command:
                out = ''.join(f'/sys/devices/x/net/{name}\n' for name in names)
            else:
                for name in names:
                    self.udev(name, 'change')
        elif command[:2] == ('systemctl', 'mask'):
            self.networkd = False
        elif command[:2] == ('systemctl', 'stop') and 'systemd-networkd.service' in command:
            self.networkd = False
        elif command[:2] == ('systemctl', 'restart') and command[2] == 'arche-kill-switch.service':
            code = run_cli('apply', '--boot')[0]
        elif command[:2] == ('systemctl', 'restart') and command[2] == 'systemd-networkd.service':
            code = self.start_networkd()
        return subprocess.CompletedProcess(command, code, out)

    def start_networkd(self):
        code = run_cli('guard', 'systemd-networkd')[0]
        self.networkd, self.settings = not code, 'tunnel' if self.configured else 'own'
        self.bring_up()
        return code

    def reboot(self):
        self.tables, self.networkd = 'none', False
        tunnel.ADDRESSES.unlink(missing_ok=True)
        tunnel.STOPPED.unlink(missing_ok=True)
        for card in self.cards.values():
            card['up'] = 0
        for name, card in list(self.cards.items()):
            self.plug(name, {key: card[key] for key in card if key not in ('address', 'up')})
        assert run_cli('apply', '--boot')[0] == 0
        self.start_networkd()

    def command(self, name, stop_at=0):
        self.steps, self.stop_at = 0, stop_at
        try:
            return run_cli(*([name, '-'] if name == 'set' else [name]), stdin=BASE)
        except KeyboardInterrupt:
            return None
        finally:
            self.stop_at = 0

    def patches(self):
        stack = ExitStack()
        for name, value in {
                'run': self.run, 'load_rules': self.load, 'configure': self.configure, 'unconfigure': self.unconfigure, 'forget': lambda root: None,
                'configured': lambda root: self.configured, 'stored_server': lambda root: server, 'uids': lambda root: (968, 976),
                'packet_mark': lambda root: MARK, 'kill_switch_state': lambda server: self.tables != 'none', 'in_chroot': lambda: False,
                'loaded_tables': lambda: {('inet', tunnel.TABLE)} if self.tables != 'none' else set(), 'xray_replaced': lambda: False,
                'blocks_everything': lambda: self.tables == 'blocked', 'check_network_files': lambda root: None, 'require_root': lambda: None,
                'listed': lambda *_: ['systemd-networkd.service'] if self.networkd else [],
                'active': lambda unit: False, 'enabled': lambda unit: True, 'running_managers': list, 'enabled_managers': list,
                'unlimited_containers': lambda: False, 'permanent_address': lambda name: self.cards[name].get('permanent', self.cards[name]['factory'])}.items():
            stack.enter_context(patch.object(tunnel, name, value))
        stack.enter_context(patch.object(Path, 'write_text', return_value=2))
        return stack


CARDS = {'eth0': {'factory': '00:11:22:33:44:55'}, 'eth1': {'factory': '00:11:22:33:44:66', 'link': '02:aa:bb:cc:dd:01'},
         'eth2': {'factory': '00:11:22:33:44:77', 'refuses': True}, 'eth3': {'factory': '02:aa:bb:cc:dd:02', 'permanent': None}}


def computer(cards=CARDS):
    shutil.rmtree(tunnel.CARDS)
    tunnel.CARDS.mkdir()
    for path in (tunnel.ADDRESSES, tunnel.STOPPED):
        path.unlink(missing_ok=True)
    made = Computer({})
    with made.patches():
        for name, card in cards.items():
            made.plug(name, card)
        made.start_networkd()
    return made


def check(made, history):
    assert not made.direct & made.tunneled, (history, made.direct & made.tunneled)
    assert not made.named, (history, made.named)


made = computer()
with made.patches():
    code, out, err = made.command('set')
    assert code == 0 and 'eth2 does not accept a new MAC address, so it stays off while the tunnel is on.\n' in out and 'eth1' not in out, (code, out)
    assert [card['up'] for card in made.cards.values()] == [1, 1, 0, 1] and len(made.tunneled) == 3, made.cards
    first = set(made.tunneled)
    for step in (made.reboot, lambda: made.command('set'), lambda: made.command('apply')):
        step()
        check(made, 'set')
    assert len(made.tunneled) == 9 and first < made.tunneled, 'new at every start and every "set", kept by an upgrade'
    assert made.command('off')[0] == 0 and made.cards['eth0']['address'] == CARDS['eth0']['factory'] and made.cards['eth2']['up'], made.cards
    check(made, 'off')
    assert made.command('off')[0] == 0 and made.cards['eth0']['address'] == CARDS['eth0']['factory'], '"off" again changes nothing'
# The two ways in which "set" once kept an address: "off" twice, and an address that the user chose.
for before in (['off', 'off'], ['custom']):
    made = computer({'eth0': CARDS['eth0']})
    with made.patches():
        for name in ['set', *before] if before[0] == 'off' else before:
            if name == 'custom':
                made.cards['eth0']['address'] = '02:aa:bb:cc:dd:03'
                made.look()
            else:
                made.command(name)
        made.command('set')
        assert made.tunneled
        check(made, before)
# Any order of "set", "off", upgrades, reboots, new cards and own addresses, interrupted anywhere.
random.seed(7)
for _ in range(150):
    made, history = computer(), []
    with made.patches():
        for _ in range(12):
            what = random.choice(('set', 'set', 'off', 'off', 'apply', 'reboot', 'plug', 'custom', 'networkd', 'kill-switch'))
            stop_at = random.choice((0, 0, random.randrange(1, 60)))
            history.append((what, stop_at))
            if what in ('set', 'off', 'apply'):
                made.command(what, stop_at)
            elif what == 'reboot':
                made.reboot()
            elif what == 'plug':
                name = random.choice(list(CARDS))
                made.plug(name, CARDS[name])
            elif what == 'custom' and made.tables == 'none':
                card = made.cards['eth0']
                card['address'] = ':'.join(['02', *(f'{random.randrange(256):02x}' for _ in range(5))])
                made.write('eth0')
                made.look()
            elif what == 'networkd':  # a program starts it in between
                made.start_networkd()
            elif what == 'kill-switch':
                run_cli('apply', '--boot')
            check(made, history)
        made.command('off')
        assert made.command('set')[0] == 0
        check(made, history)

print('Tunnel share links, configuration, kill switch, units and addresses passed')
sys.exit(0)
