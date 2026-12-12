#!/usr/bin/env python3
"""Leak test for the Xray tunnel: capture every frame a tunneled guest sends.

Boots the image from tunnel-image.sh under OVMF with a user-mode network and a
real VLESS+REALITY server on the host, records the guest network device with
filter-dump from power-on, exercises the tunnel, and fails if the guest sends
anything but ARP, anonymous DHCPv4, or TCP to the tunnel server.

  sudo tests/qemu/tunnel-leak.py IMAGE_DIR REPO_DIR [--work DIR]

IMAGE_DIR holds disk.raw and server.json; REPO_DIR holds the xray package that
provides the server binary. The server's freedom outbound needs internet access.
"""
import argparse
import collections
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tarfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import job, wait_for  # noqa: E402

FACTORY_MAC = '52:54:00:12:34:56'
SLIRP_MACS = {'52:55:0a:00:02:02', '52:55:0a:00:02:03'}
SERVER_IP = '10.0.2.2'

PRELUDE = r'''
fail() { if "$@"; then echo "UNEXPECTED SUCCESS: $*"; return 1; fi; echo "blocked as expected: $*"; }
nic=$(basename "$(dirname "$(ls -d /sys/class/net/*/device | head -n1)")")
udp_probe() {  # UDP to public resolvers and LAN services; must never leave unencrypted
  python3 - "$@" <<'PY'
import socket, sys
for target in (('8.8.8.8', 53), ('162.159.200.1', 123), ('224.0.0.251', 5353), ('239.255.255.250', 1900), ('10.0.2.255', 137)):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    if len(sys.argv) > 1:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, sys.argv[1].encode())
    try:
        s.sendto(b'arche-leak-probe', target)
        print('sent (must stay inside)', target)
    except OSError as error:
        print('refused', target, error)
PY
}
'''

READY = r'''
for attempt in $(seq 120); do arche-tunnel status >/dev/null && break; sleep 1; done
arche-tunnel status
arche-tunnel test --wait 90
ip -d link show dev $nic | grep permaddr
cat /sys/class/net/$nic/address /etc/machine-id
'''

CHECKS = r'''
systemctl is-active arche-kill-switch.service arche-tunnel.service systemd-networkd.service systemd-resolved.service
systemctl show -p Requires -p After systemd-networkd.service iwd.service systemd-resolved.service systemd-timesyncd.service | grep -c arche-kill-switch
ip rule
ip route show table 7353 | grep -q 'default dev xray0'
test -z "$(ip -6 addr show dev $nic)"
test "$(cat /proc/sys/net/ipv6/conf/$nic/disable_ipv6)" = 1
nft list table inet arche_tunnel
resolvectl dns
resolvectl status | grep -q 'DNSOverTLS'
fail grep -q 10.0.2.3 <(resolvectl dns $nic)
resolvectl query archlinux.org
getent ahostsv4 example.org
curl -fsS --max-time 30 -o /dev/null https://archlinux.org/
curl -fsS --max-time 30 https://www.cloudflare.com/cdn-cgi/trace | grep -E '^(ip|warp)='
ping -c2 -W2 1.1.1.1 || true
fail ping -c1 -W2 -I $nic 10.0.2.2
fail ping -c1 -W2 -I $nic 1.1.1.1
fail curl -6 -sS --max-time 5 'https://[2606:4700:4700::1111]/'
fail ping -6 -c1 -W2 ff02::1%$nic
fail runuser -u xray -- curl -sS --max-time 5 http://1.1.1.1/
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
fail resolvectl query --protocol=llmnr-ipv4 leaktest-peer
fail resolvectl query --protocol=mdns-ipv4 leaktest-peer.local
udp_probe
udp_probe $nic
timedatectl timesync-status || true
'''

TUNNEL_DOWN = r'''
systemctl stop arche-tunnel.service
fail ip link show xray0
fail curl -sS --max-time 5 http://1.1.1.1/
fail timeout 20 getent ahostsv4 leaktest-down.example.org
fail ping -c1 -W2 1.1.1.1
udp_probe
status=0; arche-tunnel status || status=$?; test $status = 1
systemctl start arche-tunnel.service
arche-tunnel test --wait 90
# Kill Xray with connections in flight; it restarts by itself.
( for i in $(seq 60); do curl -s --max-time 1 -o /dev/null http://1.1.1.1/ || true; udp_probe >/dev/null; sleep 0.1; done ) &
sleep 1
systemctl kill -s KILL arche-tunnel.service
wait
arche-tunnel test --wait 90
'''

NETWORK_RESTARTS = r'''
systemctl restart systemd-networkd.service
arche-tunnel test --wait 90
networkctl reconfigure $nic
arche-tunnel test --wait 90
ip link set $nic down; sleep 2; ip link set $nic up
arche-tunnel test --wait 90
networkctl renew $nic
systemctl restart systemd-resolved.service systemd-timesyncd.service
arche-tunnel test --wait 90
systemctl restart arche-kill-switch.service
arche-tunnel test --wait 90
# An nftables.conf that starts with "flush ruleset": the kill switch comes back.
printf 'flush ruleset\ntable inet filter {\n  chain input { type filter hook input priority filter; policy accept; }\n}\n' > /etc/nftables.conf
systemctl start nftables.service
arche-tunnel status
systemctl restart nftables.service
arche-tunnel status
arche-tunnel test --wait 90
'''

CONTAINERS = r'''
# A container network like Docker's: veth, masquerade, and forward/output
# chains in another table that accept everything.
ip netns add leak1
ip link add vh1 type veth peer name vc1 netns leak1
ip addr add 10.99.0.1/24 dev vh1; ip link set vh1 up
ip -n leak1 addr add 10.99.0.2/24 dev vc1; ip -n leak1 link set vc1 up; ip -n leak1 link set lo up
ip -n leak1 route add default via 10.99.0.1
sysctl -w net.ipv4.ip_forward=1
nft -f - <<'NFT'
table ip dockerish {
  chain forward { type filter hook forward priority filter - 10; policy accept; counter accept; }
  chain output { type filter hook output priority filter - 10; policy accept; counter accept; }
  chain postrouting { type nat hook postrouting priority srcnat; policy accept; ip saddr 10.99.0.0/24 masquerade; }
}
NFT
ip netns exec leak1 curl -fsS --max-time 30 -o /dev/null http://1.1.1.1/
ip netns exec leak1 curl -fsS --max-time 30 -o /dev/null --resolve archlinux.org:443:$(getent ahostsv4 archlinux.org | awk 'NR==1{print $1}') https://archlinux.org/
# Route the container around the tunnel: the kill switch still drops it.
ip rule add from 10.99.0.0/24 lookup main priority 100
fail ip netns exec leak1 curl -sS --max-time 5 http://1.1.1.1/
fail ip netns exec leak1 ping -c1 -W2 10.0.2.2
ip netns exec leak1 bash -c "$(declare -f udp_probe); udp_probe"
ip rule del priority 100
# And the host itself.
ip rule add lookup main priority 100
fail curl -sS --max-time 5 http://1.1.1.1/
fail ping -c1 -W2 10.0.2.2
udp_probe
ip rule del priority 100
ip netns exec leak1 curl -fsS --max-time 30 -o /dev/null http://1.1.1.1/
nft list table ip dockerish | grep counter
nft delete table ip dockerish
ip netns del leak1
# A bridge with the physical interface in it, like a VM host's: bridged frames are dropped.
ip netns add leak2
ip link add br-leak type bridge
ip link add vh2 type veth peer name vc2 netns leak2
ip link set vh2 master br-leak; ip link set vh2 up
ip link set $nic master br-leak; ip link set br-leak up
ip -n leak2 addr add 10.0.2.77/24 dev vc2; ip -n leak2 link set vc2 up
ip -n leak2 route add default via 10.0.2.2
fail ip netns exec leak2 ping -c2 -W2 10.0.2.2
fail ip netns exec leak2 curl -sS --max-time 5 http://1.1.1.1/
ip netns exec leak2 bash -c "$(declare -f udp_probe); udp_probe"
ip link set $nic nomaster
ip link del br-leak
ip netns del leak2
networkctl reconfigure $nic
arche-tunnel test --wait 120
'''

TURN_OFF = r'''
arche-tunnel off
status=0; arche-tunnel status || status=$?; test $status = 3
fail nft list table inet arche_tunnel
test ! -e /etc/xray/arche.json -a ! -e /etc/arche-tunnel/kill-switch.nft -a ! -e /etc/systemd/network/00-arche-tunnel-ether.network
for attempt in $(seq 60); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 2; done
curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
test "$(cat /proc/sys/net/ipv6/conf/$nic/disable_ipv6)" = 0
'''

PREPARE_SET = rf'''
# Quiet the network before the second capture: it should record only what "set" does.
systemctl stop 'systemd-networkd*' 'systemd-resolved*' systemd-timesyncd.service iwd.service
ip link set $nic down
ip -4 addr flush dev $nic
ip link set $nic address {FACTORY_MAC}
'''

RUNTIME_SET = r'''
arche-tunnel set /run/arche-test/link.txt
arche-tunnel test --wait 90
arche-tunnel status
cat /sys/class/net/$nic/address
test "$(cat /sys/class/net/$nic/address)" != 52:54:00:12:34:56
curl -fsS --max-time 30 -o /dev/null https://archlinux.org/
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
udp_probe $nic
'''

CORRUPT = r'''
printf 'table inet arche_tunnel {\n  this is not a ruleset\n' > /etc/arche-tunnel/kill-switch.nft
sync
'''

BROKEN_BOOT = r'''
sleep 20
systemctl is-failed arche-kill-switch.service
fail systemctl is-active systemd-networkd.service
fail systemctl is-active systemd-resolved.service
fail systemctl is-active systemd-timesyncd.service
fail systemctl is-active iwd.service
fail systemctl is-active arche-tunnel.service
test -z "$(ip -4 addr show dev $nic)"
ip link show $nic
'''


class CoverPage(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'<!doctype html><title>Example</title><p>Example page.\n'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TLSTarget:
    """The REALITY cover site: a local TLS 1.3 server."""

    def __init__(self, work):
        key, cert = work / 'cover.key', work / 'cover.crt'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                        '-keyout', str(key), '-out', str(cert), '-days', '2', '-subj', '/CN=www.example.com',
                        '-addext', 'subjectAltName=DNS:www.example.com'], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(cert, key)
        context.set_alpn_protocols(['h2', 'http/1.1'])
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), CoverPage)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Server:
    """VLESS+REALITY server on the host, reached by the guest at 10.0.2.2."""

    def __init__(self, work, repo, keys, target_port):
        package = sorted(Path(repo).glob('xray-[0-9]*.pkg.tar.zst'))[-1]
        self.binary = work / 'xray-server'
        subprocess.run(['tar', '--zstd', '-xOf', str(package), 'usr/bin/xray'], stdout=open(self.binary, 'wb'), check=True)
        self.binary.chmod(0o755)
        config = {
            'log': {'loglevel': 'warning', 'access': '', 'error': ''},
            'inbounds': [{
                'listen': '127.0.0.1', 'port': int(keys['port']), 'protocol': 'vless',
                'settings': {'clients': [{'id': keys['uuid'], 'flow': 'xtls-rprx-vision'}], 'decryption': 'none'},
                'streamSettings': {'network': 'raw', 'security': 'reality', 'realitySettings': {
                    'target': f'127.0.0.1:{target_port}', 'serverNames': ['www.example.com'],
                    'privateKey': keys['private_key'], 'shortIds': [keys['short_id']]}},
            }],
            'outbounds': [{'protocol': 'freedom'}],
        }
        path = work / 'server.json'
        path.write_text(json.dumps(config, indent=2))
        path.chmod(0o600)
        self.log = work / 'server.log'
        self.output = open(self.log, 'w')
        self.process = subprocess.Popen([str(self.binary), 'run', '-c', str(path)], stdout=self.output, stderr=self.output)
        time.sleep(2)
        if self.process.poll() is not None:
            raise RuntimeError('xray server did not start:\n' + self.log.read_text())

    def stop(self):
        self.process.terminate()
        self.process.wait(timeout=10)
        self.output.close()


class Guest:
    def __init__(self, work, image):
        self.work, self.image = work, image
        self.qmp = work / 'qmp.sock'
        self.process = None

    def start(self, label, capture):
        self.qmp.unlink(missing_ok=True)
        args = [
            'qemu-system-x86_64', '-name', 'arche-tunnel-leak', '-machine', 'q35,accel=kvm', '-cpu', 'host',
            '-smp', '2', '-m', '2048', '-display', 'none',
            '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
            '-drive', f'if=pflash,format=raw,file={self.work / "vars.fd"}',
            '-drive', f'if=none,id=disk,format=raw,file={self.image}',
            '-device', 'virtio-blk-pci,drive=disk,bootindex=0',
            '-netdev', 'user,id=n0',
            '-device', f'virtio-net-pci,netdev=n0,mac={FACTORY_MAC}',
            # Records every frame in both directions from power-on.
            '-object', f'filter-dump,id={capture},netdev=n0,file={self.work / (capture + ".pcap")}',
            '-virtfs', f'local,path={self.work / "share"},mount_tag=archetest,security_model=none',
            '-qmp', f'unix:{self.qmp},server=on,wait=off',
            '-serial', f'file:{self.work / (label + "-serial.log")}',
        ]
        self.log = open(self.work / (label + '-qemu.log'), 'w')
        self.process = subprocess.Popen(args, stdout=self.log, stderr=self.log)
        wait_for(self.qmp.exists, 20, 'QMP socket')

    def command(self, name, arguments=None):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.connect(str(self.qmp))
            connection.settimeout(15)
            with connection.makefile('rwb') as stream:
                stream.readline()
                for command, args in (('qmp_capabilities', {}), (name, arguments or {})):
                    stream.write((json.dumps({'execute': command, 'arguments': args}) + '\n').encode())
                    stream.flush()
                    while True:
                        reply = json.loads(stream.readline())
                        if 'error' in reply:
                            raise RuntimeError(reply)
                        if 'return' in reply:
                            break
                return reply['return']

    def capture(self, name):
        self.command('object-add', {'qom-type': 'filter-dump', 'id': name, 'netdev': 'n0',
                                    'file': str(self.work / (name + '.pcap'))})

    def end_capture(self, name):
        self.command('object-del', {'id': name})

    def stop(self):
        if self.process and self.process.poll() is None:
            self.command('system_powerdown')
            try:
                self.process.wait(timeout=90)
            except subprocess.TimeoutExpired:
                self.command('quit')
                self.process.wait(timeout=15)
        self.log.close()


def frames(path):
    data = path.read_bytes()
    magic = data[:4]
    endian = '<' if magic in (b'\xd4\xc3\xb2\xa1', b'\x4d\x3c\xb2\xa1') else '>'
    assert struct.unpack(endian + 'I', data[20:24])[0] == 1, 'not an Ethernet capture'
    offset = 24
    while offset + 16 <= len(data):
        _, _, captured, _ = struct.unpack(endian + 'IIII', data[offset:offset + 16])
        yield data[offset + 16:offset + 16 + captured]
        offset += 16 + captured


def mac(raw):
    return ':'.join(f'{byte:02x}' for byte in raw)


def dhcp_problems(frame, source):
    """Identity checks on a DHCP client packet (RFC 7844 anonymity profile)."""
    ip_header = (frame[14] & 0x0f) * 4
    bootp = frame[14 + ip_header + 8:]
    problems = []
    if bootp[0] != 1 or mac(bootp[28:34]) != source:
        problems.append('chaddr differs from the frame source')
    if bootp[236:240] != b'\x63\x82\x53\x63':
        return problems + ['no DHCP magic cookie']
    options, index = {}, 240
    while index < len(bootp) and bootp[index] != 255:
        if bootp[index] == 0:
            index += 1
            continue
        code, length = bootp[index], bootp[index + 1]
        options[code] = bootp[index + 2:index + 2 + length]
        index += 2 + length
    for code, name in ((12, 'host name'), (81, 'client FQDN'), (60, 'vendor class'), (77, 'user class'),
                       (124, 'vendor identifying class'), (125, 'vendor information')):
        if code in options:
            problems.append(f'sends option {code} ({name}): {options[code]!r}')
    if 61 in options and options[61] != b'\x01' + bootp[28:34]:
        problems.append(f'client identifier is not the MAC address: {options[61].hex()}')
    return problems


def analyze(path, port, secrets):
    """Classify every frame the guest sent. Returns (stats, unexpected, guest MACs)."""
    stats, unexpected, sources = collections.Counter(), [], set()
    for number, frame in enumerate(frames(path), 1):
        stats['total frames'] += 1
        source, ethertype = mac(frame[6:12]), struct.unpack('!H', frame[12:14])[0]
        if source in SLIRP_MACS:
            stats['received'] += 1
            continue
        stats['sent by guest'] += 1
        sources.add(source)
        for secret in secrets:
            if secret and secret in frame:
                unexpected.append((number, f'frame contains {secret!r}'))
        if ethertype == 0x0806:
            stats['ARP'] += 1
            continue
        if ethertype != 0x0800:
            unexpected.append((number, f'ethertype {ethertype:#06x}'))
            continue
        ip_header = (frame[14] & 0x0f) * 4
        protocol, destination = frame[23], '.'.join(map(str, frame[30:34]))
        ports = struct.unpack('!HH', frame[14 + ip_header:14 + ip_header + 4]) if protocol in (6, 17) else None
        if protocol == 17 and ports == (68, 67):
            stats['DHCP'] += 1
            unexpected.extend((number, problem) for problem in dhcp_problems(frame, source))
        elif protocol == 6 and destination == SERVER_IP and ports[1] == port:
            stats['TCP to the tunnel server'] += 1
        else:
            unexpected.append((number, f'IPv4 protocol {protocol} to {destination} ports {ports}'))
    return stats, unexpected, sources


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('image', type=Path)
    parser.add_argument('repo', type=Path)
    parser.add_argument('--work', type=Path, default=Path(__file__).resolve().parents[2] / 'out/tunnel-leak')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('run with sudo (KVM and the 9p share)')
    work = args.work.resolve()
    if work.exists():
        parser.error(f'{work} exists; use a fresh work directory')
    (work / 'share/jobs').mkdir(parents=True)
    keys = json.loads((args.image / 'server.json').read_text())
    port = int(keys['port'])
    image = work / 'disk.raw'
    shutil.copyfile(args.image / 'disk.raw', image)
    shutil.copyfile('/usr/share/OVMF/OVMF_VARS_4M.fd', work / 'vars.fd')
    link = work / 'share/link.txt'
    link.write_text(keys['link'] + '\n')
    link.chmod(0o600)

    def run_job(name, script, timeout=600):
        job(work, name, PRELUDE + script, timeout)
        return (work / 'share/jobs' / (name + '.sh.log')).read_text()

    target = TLSTarget(work)
    server = Server(work, args.repo, keys, target.port)
    guest = Guest(work, image)
    results, boot_macs = {}, []
    secrets = [b'leaktest', keys['uuid'].encode()]
    try:
        # Boot 1: the installed system, tunneled from power-on.
        guest.start('boot1', 'boot1')
        ready = run_job('boot1-ready', READY, 300)
        machine_id = re.findall(r'^[0-9a-f]{32}$', ready, re.M)[-1]
        secrets += [machine_id.encode(), bytes.fromhex(machine_id)]
        run_job('boot1-checks', CHECKS)
        run_job('boot1-tunnel-down', TUNNEL_DOWN)
        run_job('boot1-network-restarts', NETWORK_RESTARTS)
        run_job('boot1-containers', CONTAINERS)
        guest.end_capture('boot1')
        # Off restores direct networking (not captured: it is supposed to go out directly).
        run_job('off', TURN_OFF)
        # Negative control: direct traffic after "off" must be reported as leaks.
        guest.capture('control')
        run_job('control', 'curl -fsS --max-time 30 -o /dev/null https://archlinux.org/\ngetent ahostsv4 example.net')
        guest.end_capture('control')
        run_job('prepare-set', PREPARE_SET)
        guest.capture('runtime-set')
        run_job('runtime-set', RUNTIME_SET)
        run_job('runtime-set-checks', CHECKS)
        guest.stop()
        # Boot 2: a new random MAC address, still no leaks.
        guest.start('boot2', 'boot2')
        run_job('boot2-ready', READY, 300)
        run_job('boot2-corrupt', CORRUPT)
        guest.stop()
        # Boot 3: the kill switch does not load, so the network never comes up.
        guest.start('boot3', 'boot3')
        run_job('boot3-no-network', BROKEN_BOOT, 300)
        guest.stop()
    finally:
        if guest.process and guest.process.poll() is None:
            guest.command('quit')
        server.stop()
        target.server.shutdown()

    failed = False
    for capture in ('boot1', 'runtime-set', 'boot2', 'boot3'):
        stats, unexpected, sources = analyze(work / (capture + '.pcap'), port, secrets)
        stats['unexpected'] = len(unexpected)
        results[capture] = dict(stats, guest_macs=sorted(sources))
        print(f'{capture}: ' + ', '.join(f'{key} {value}' for key, value in stats.items()), flush=True)
        print(f'  guest MAC addresses: {", ".join(sorted(sources)) or "none"}')
        for number, problem in unexpected[:20]:
            print(f'  UNEXPECTED frame {number}: {problem}')
        bad_macs = [source for source in sources if source == FACTORY_MAC or not int(source[:2], 16) & 2]
        if unexpected or bad_macs:
            failed = True
            if bad_macs:
                print(f'  UNEXPECTED: factory or global MAC address in use: {bad_macs}')
        if capture != 'boot3':
            boot_macs.append(sources)
    if results['boot3'].get('sent by guest', 0):
        failed = True
        print('UNEXPECTED: the guest sent frames with a broken kill switch')
    if boot_macs[0] & boot_macs[2] or not boot_macs[0] or not boot_macs[2]:
        failed = True
        print('UNEXPECTED: the MAC address did not change between boots')
    control, leaks, _ = analyze(work / 'control.pcap', port, secrets)
    print(f'control (tunnel off): {control["sent by guest"]} frames sent, {len(leaks)} reported as leaks')
    if not leaks:
        failed = True
        print('UNEXPECTED: the analyzer did not notice direct traffic')
    tunnel_traffic = (work / 'server.log').read_text()
    for destination in ('1.1.1.1:853', '9.9.9.9:853'):
        print(f'server forwarded {destination}: {tunnel_traffic.count(destination)} connections')
    if '853' not in tunnel_traffic or 'accepted' not in tunnel_traffic:
        failed = True
        print('UNEXPECTED: the server saw no DNS over TLS through the tunnel')
    (work / 'results.json').write_text(json.dumps(results, indent=2))
    print('FAILED' if failed else 'PASSED: no frame left the guest outside the tunnel')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
