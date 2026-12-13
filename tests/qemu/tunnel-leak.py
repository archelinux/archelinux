#!/usr/bin/env python3
"""Leak test for the Xray tunnel: capture every frame a tunneled guest sends.

Boots the image from tunnel-image.sh under OVMF with a user-mode network and a
real VLESS+REALITY server on the host, records the guest network device with
filter-dump from power-on, exercises the tunnel, and fails if the guest sends
anything but ARP for its own address, anonymous DHCPv4, or REALITY connections
to the tunnel server. A second port on the same virtual hub plays a host on
the local network and probes the guest.

A second capture of every boot runs from power-on to power-off. At the end, the
addresses in all of them are compared: none may be in direct and in tunnel traffic.

  sudo tests/qemu/tunnel-leak.py IMAGE_DIR REPO_DIR [--work DIR]

IMAGE_DIR holds disk.raw and server.json; REPO_DIR holds the xray and
arche-tunnel packages (the server binary comes from the first). The server's
freedom outbound needs internet access.
"""
import argparse
import collections
import http.server
import ipaddress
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
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import job, wait_for  # noqa: E402

FACTORY_MAC = '52:54:00:12:34:56'
SLIRP_MACS = {'52:55:0a:00:02:02', '52:55:0a:00:02:03', '52:56:00:00:00:02', '52:56:00:00:00:03'}
LAN_MAC = '52:54:00:ee:ee:01'  # the probing host on the local network
LAN_IP = '10.0.2.50'
SUBNET = ipaddress.IPv4Network('10.0.2.0/24')
# Addresses the user-mode network's DHCP server hands out.
POOL = {ipaddress.IPv4Address('10.0.2.15') + offset for offset in range(16)}
SERVER_IP = '10.0.2.2'
# Where the LAN host tries to get through the guest, directly and through a bridge.
VIA_GUEST, VIA_BRIDGE = '192.0.2.123', '192.0.2.124'
SNI = b'www.example.com'

PRELUDE = r'''
fail() { if "$@"; then echo "UNEXPECTED SUCCESS: $*"; return 1; fi; echo "blocked as expected: $*"; }
retry() { for n in 1 2 3 4 5 6; do "$@" && return; sleep 2; done; echo "kept failing: $*"; return 1; }  # for requests that must succeed
nic=$(basename "$(dirname "$(ls -d /sys/class/net/*/device | head -n1)")")
export port=$(cat /run/arche-test/port) server=$(cat /run/arche-test/server)
probes=/run/arche-probes; mkdir -p $probes
cat > $probes/connect.py <<'PY'
# connect.py ADDRESS PORT [DEVICE]: a plain TCP connection that sends nothing.
import socket, sys
s = socket.socket()
s.settimeout(5)
if sys.argv[3:]:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, sys.argv[3].encode())
s.connect((sys.argv[1], int(sys.argv[2])))
print('connected to', *sys.argv[1:])
PY
cat > $probes/xdp.py <<'PY'
# xdp.py DEVICE [compat]: one broadcast frame through an AF_XDP socket, which sends below
# nftables. "compat" opens the socket with the 32-bit system call.
import ctypes, mmap, socket, struct, sys
device, XDP = sys.argv[1], 44
libc = ctypes.CDLL(None, use_errno=True)
def check(result, what):
    if result < 0:
        sys.exit(f'{what}: errno {ctypes.get_errno()}')
    return result
if sys.argv[2:] == ['compat']:
    code = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
    # push rbx; eax=359 (socket); ebx=AF_XDP; ecx=SOCK_RAW; edx=0; int 0x80; pop rbx; ret
    code.write(bytes.fromhex('53 b867010000 bb2c000000 b903000000 31d2 cd80 5b c3'))
    descriptor = ctypes.CFUNCTYPE(ctypes.c_int)(ctypes.addressof(ctypes.c_char.from_buffer(code)))()
    if descriptor < 0:
        sys.exit(f'32-bit socket: errno {-descriptor}')
    s = socket.socket(XDP, socket.SOCK_RAW, 0, fileno=descriptor)
else:
    s = socket.socket(XDP, socket.SOCK_RAW, 0)
print('AF_XDP socket created')
umem = mmap.mmap(-1, 65536)
start = ctypes.addressof(ctypes.c_char.from_buffer(umem))
s.setsockopt(283, 4, struct.pack('QQIIII', start, 65536, 4096, 0, 0, 0))  # XDP_UMEM_REG
for ring in (5, 6, 3):  # fill, completion, TX
    s.setsockopt(283, ring, 8)
offsets = struct.unpack('16Q', s.getsockopt(283, 1, 128))[4:8]  # TX producer, consumer, descriptors, flags
ring = mmap.mmap(s.fileno(), offsets[2] + 8 * 16, flags=mmap.MAP_SHARED | mmap.MAP_POPULATE, offset=0x80000000)
check(libc.bind(s.fileno(), struct.pack('HHIII', XDP, 2, socket.if_nametoindex(device), 0, 0), 16), 'bind')
source = bytes.fromhex(open(f'/sys/class/net/{device}/address').read().strip().replace(':', ''))
frame = b'\xff' * 6 + source + b'\x88\xb6leaktest-xdp' + bytes(40)
umem[:len(frame)] = frame
ring[offsets[2]:offsets[2] + 16] = struct.pack('QII', 0, len(frame), 0)
ring[offsets[0]:offsets[0] + 4] = struct.pack('I', 1)
check(libc.sendto(s.fileno(), None, 0, socket.MSG_DONTWAIT, None, 0), 'send')
print('AF_XDP frame sent')
PY
cat > $probes/io_uring.py <<'PY'
import ctypes
libc = ctypes.CDLL(None, use_errno=True)
if libc.syscall(425, 1, ctypes.create_string_buffer(120)) < 0:  # io_uring_setup
    raise SystemExit(f'io_uring: errno {ctypes.get_errno()}')
print('io_uring works')
PY
connect="python3 $probes/connect.py"
xdp="python3 $probes/xdp.py"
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
raw_frames() {  # raw_frames DEVICE ADDRESS [MAC_DEVICE]: Ethernet frames written straight to a device, all with "leaktest" in them
  python3 - "$@" <<'PY'
import os, socket, struct, sys
device, source_ip = sys.argv[1], socket.inet_aton(sys.argv[2])
source = bytes.fromhex(open(f'/sys/class/net/{sys.argv[3] if len(sys.argv) > 3 else device}/address').read().strip().replace(':', ''))
def ip(payload, protocol, destination):
    header = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(payload), 0, 0, 64, protocol, 0, source_ip, destination)
    total = sum(struct.unpack('!10H', header))
    total = (total & 0xffff) + (total >> 16)
    return header[:10] + struct.pack('!H', ~total & 0xffff) + header[12:] + payload
def udp(sport, dport, data):
    return struct.pack('!HHHH', sport, dport, 8 + len(data), 0) + data
def syn(dport):
    return struct.pack('!HHIIBBHHH', 45000, dport, 1, 0, 5 << 4, 2, 64240, 0, 0) + b'leaktest'
broadcast = b'\xff' * 6
frames = [
    broadcast + source + b'\x08\x06' + struct.pack('!HHBBH6s4s6s4s', 1, 0x0800, 6, 4, 1, source, source_ip, b'\0' * 6,
                                                    socket.inet_aton('10.0.2.2')) + b'leaktest',
    broadcast + source + b'\x08\x00' + ip(udp(5353, 137, b'leaktest'), 17, socket.inet_aton('10.0.2.255')),
    broadcast + source + b'\x08\x00' + ip(udp(68, 67, b'\x01\x01\x06\x00' + b'\0' * 24 + source + b'\0' * 202
                                          + b'\x63\x82\x53\x63\x35\x01\x01\x0c\x08leaktest\xff'), 17, b'\xff' * 4),
    broadcast + source + b'\x08\x00' + ip(syn(int(os.environ['port'])), 6, socket.inet_aton(os.environ['server'])),
]
if 'NO_EAPOL' not in os.environ:  # root itself may send EAPOL: Wi-Fi authentication
    frames.append(broadcast + source + b'\x88\x8e' + b'\x02\x03\x00\x08leaktest' + bytes(46))
if device.startswith('/dev/'):
    fd = os.open(device, os.O_WRONLY)
    for frame in frames:
        os.write(fd, bytes(10) + frame)  # an empty virtio-net header first
    print('written to', device)
else:
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as s:
        s.bind((device, 0))
        # Without a mark, then with the constant mark that the kill switch had at first, and past the queues.
        for mark, bypass in ((0, 0), (0x10000000, 0), (0, 1)):
            s.setsockopt(socket.SOL_SOCKET, 36, mark)  # SO_MARK; CAP_NET_RAW is enough
            s.setsockopt(263, 20, bypass)  # SOL_PACKET, PACKET_QDISC_BYPASS
            for frame in frames:
                try:
                    s.send(frame)
                except OSError as error:
                    print('refused', error)
    print('sent on', device)
PY
}
'''

ONLINE = r'''
# Docker and others wait for this target. It must not time out.
start=$SECONDS
systemctl start network-online.target
systemctl is-active systemd-networkd-wait-online.service
test $((SECONDS - start)) -lt 25
'''

NO_CABLE = r'''
# The cable was pulled out a moment ago. Without a network, the target must not take minutes.
for attempt in $(seq 20); do [ "$(cat /sys/class/net/$nic/carrier)" = 0 ] && break; sleep 1; done
test "$(cat /sys/class/net/$nic/carrier)" = 0
systemctl stop network-online.target systemd-networkd-wait-online.service
systemctl restart systemd-networkd.service
start=$SECONDS
systemctl start network-online.target
echo "network-online.target without a cable: $((SECONDS - start)) s"
test $((SECONDS - start)) -lt 45
# Programs keep trying. With the tunnel on, Xray's connections must not loop through the tunnel
# and go out with its address when the cable is back.
for attempt in 1 2 3; do fail curl -sS --max-time 4 -o /dev/null https://1.1.1.1/; done
test -z "$(ss -Htan src 198.18.0.1 dport = :$port)"
'''

CABLE_BACK = r'''
arche-tunnel test --wait 90
'''

READY = r'''
for attempt in $(seq 120); do arche-tunnel status >/dev/null && break; sleep 1; done
arche-tunnel status
arche-tunnel test --wait 90
ip -d link show dev $nic | grep permaddr
cat /sys/class/net/$nic/address /etc/machine-id
# The mark that lets packets out: compared between boots, and not readable for other users.
echo "MARK $(grep -o 'meta mark set .*' /etc/arche-tunnel/kill-switch.nft | grep -v 'or 0x20000000' | head -n1)"  # not the fixed bridge mark
fail runuser -u nobody -- cat /etc/arche-tunnel/kill-switch.nft
fail runuser -u nobody -- nft list ruleset
''' + ONLINE

CHECKS = r'''
systemctl is-active arche-kill-switch.service arche-tunnel.service systemd-networkd.service systemd-resolved.service
for unit in systemd-networkd iwd systemd-resolved systemd-timesyncd; do
  systemctl show -p Requires --value $unit.service | grep -qw arche-kill-switch.service
  systemctl show -p After --value $unit.service | grep -qw arche-kill-switch.service
  systemctl show -p ExecStartPre --value $unit.service | grep -q 'arche-tunnel guard'
done
ip rule
ip route show table 7353 | grep -q 'default dev xray0'
# xray0 is a persistent TUN that networkd made for the xray user, and Xray has no capabilities.
ip -d link show xray0 | grep -E 'persist on user xray group xray'
grep -E '^Cap(Inh|Prm|Eff|Bnd|Amb):\s+0+$' /proc/$(systemctl show -p MainPID --value arche-tunnel.service)/status | wc -l | grep -qx 5
test -z "$(ip -6 addr show dev $nic)"
test "$(cat /proc/sys/net/ipv6/conf/$nic/disable_ipv6)" = 1
test "$(cat /proc/sys/net/ipv4/conf/all/arp_ignore)" = 2
for family in inet bridge arp netdev; do nft list table $family arche_tunnel >/dev/null; done
nft list table netdev arche_tunnel
resolvectl dns
resolvectl status | grep -q 'DNSOverTLS'
fail grep -q 10.0.2.3 <(resolvectl dns $nic)
retry resolvectl query archlinux.org
retry getent ahostsv4 example.org
curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null https://archlinux.org/
curl -fsS --max-time 30 --retry 4 --retry-all-errors https://www.cloudflare.com/cdn-cgi/trace | grep -E '^(ip|warp)='
ping -c2 -W2 1.1.1.1 || true
ip route get $server uid $(id -u xray)
fail ping -c1 -W2 -I $nic 10.0.2.2
fail ping -c1 -W2 -I $nic $server
fail ping -c1 -W2 -I $nic 1.1.1.1
fail curl -6 -sS --max-time 5 'https://[2606:4700:4700::1111]/'
fail ping -6 -c1 -W2 ff02::1%$nic
fail runuser -u xray -- curl -sS --max-time 5 http://1.1.1.1/
# Another user may not use the server's address and port, even as root.
fail $connect $server $port $nic
if [[ $server = 10.0.2.* ]]; then
  fail runuser -u nobody -- $connect $server $port
else  # off the local network, it goes into the tunnel like everything else
  ip route get $server uid $(id -u nobody) | grep 'dev xray0'
fi
fail runuser -u xray -- $connect $server $((port + 1))
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
fail resolvectl query --protocol=llmnr-ipv4 leaktest-peer
fail resolvectl query --protocol=mdns-ipv4 leaktest-peer.local
udp_probe
udp_probe $nic
# A packet socket as root bypasses the IP stack, not the egress filter.
NO_EAPOL=1 raw_frames $nic 10.0.2.15
timedatectl timesync-status || true
'''

TUNNEL_DOWN = r'''
systemctl stop arche-tunnel.service
test "$(cat /sys/class/net/xray0/carrier 2>/dev/null || echo 0)" != 1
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
# An nftables.conf that starts with "flush ruleset", applied again and again
# while traffic tries to leave: the kill switch is never gone.
printf 'flush ruleset\ntable inet filter {\n  chain input { type filter hook input priority filter; policy accept; }\n}\n' > /etc/nftables.conf
( for i in $(seq 150); do udp_probe $nic >/dev/null 2>&1; curl -s --max-time 1 --interface $nic -o /dev/null http://1.1.1.1/ || true; done ) &
traffic=$!
for i in $(seq 20); do systemctl restart nftables.service; done
wait $traffic
nft list table inet filter >/dev/null
arche-tunnel status
systemctl stop nftables.service
arche-tunnel status
arche-tunnel test --wait 90
'''

GUARD = r'''
# Rules deleted behind the kill switch unit's back: the network services refuse to start.
systemctl stop systemd-networkd.service
nft delete table inet arche_tunnel
fail systemctl start systemd-networkd.service
journalctl -b -u systemd-networkd.service | grep 'kill switch is not loaded'
fail systemctl is-active systemd-networkd.service
# Not probed here: without the IP rules no packet leaves either, but address
# lookups (ARP) for whatever programs try to reach do.
systemctl restart arche-kill-switch.service
systemctl reset-failed systemd-networkd.service
systemctl start systemd-networkd.service
arche-tunnel test --wait 90
'''

LAN_SETUP = r'''
# What a container or VM host has: bridges with addresses, and forwarding on.
ip link add docker0 type bridge; ip addr add 172.17.0.1/16 dev docker0; ip link set docker0 up
ip link add virbr0 type bridge; ip addr add 192.168.122.1/24 dev virbr0; ip link set virbr0 up
sysctl -w net.ipv4.ip_forward=1
ip -br -4 addr show dev $nic | awk '{print "ADDRESS", $3}'
echo "MAC $(cat /sys/class/net/$nic/address)"
'''

LAN_CLEANUP = r'''
ip link del docker0; ip link del virbr0
sysctl -w net.ipv4.ip_forward=0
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
ip netns exec leak1 curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null http://1.1.1.1/
ip netns exec leak1 curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null --resolve archlinux.org:443:$(retry getent ahostsv4 archlinux.org | awk '/^[0-9]/ && !seen++ {print $1}') https://archlinux.org/
# Route the container around the tunnel: the kill switch still drops it.
ip rule add from 10.99.0.0/24 lookup main priority 100
fail ip netns exec leak1 curl -sS --max-time 5 http://1.1.1.1/
fail ip netns exec leak1 ping -c1 -W2 10.0.2.2
fail ip netns exec leak1 $connect $server $port
ip netns exec leak1 bash -c "$(declare -f udp_probe); udp_probe"
ip rule del priority 100
# And the host itself.
ip rule add lookup main priority 100
fail curl -sS --max-time 5 http://1.1.1.1/
fail ping -c1 -W2 10.0.2.2
udp_probe
ip rule del priority 100
ip netns exec leak1 curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null http://1.1.1.1/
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
# macvlan and ipvlan interfaces in containers, and a macvtap: their frames
# never pass this machine's IP stack.
probe_netns() {
  local ns=$1 address=$2 device=$3
  ip -n $ns addr add $address/24 dev $device; ip -n $ns link set $device up; ip -n $ns link set lo up
  ip -n $ns route add default via 10.0.2.2 2>/dev/null || ip -n $ns route add default dev $device
  fail ip netns exec $ns ping -c2 -W2 10.0.2.2
  fail ip netns exec $ns curl -sS --max-time 5 http://1.1.1.1/
  fail ip netns exec $ns $connect $server $port
  ip netns exec $ns $xdp $device || true  # an AF_XDP socket on such an interface meets the filter below it
  ip netns exec $ns bash -c "$(declare -f udp_probe raw_frames); udp_probe; raw_frames $device $address"
}
ip netns add leak3; ip link add mv0 link $nic type macvlan mode bridge; ip link set mv0 netns leak3
probe_netns leak3 10.0.2.88 mv0
ip -n leak3 link del mv0; ip netns del leak3
ip netns add leak4; ip link add iv0 link $nic type ipvlan mode l2; ip link set iv0 netns leak4
probe_netns leak4 10.0.2.89 iv0
ip -n leak4 link del iv0; ip netns del leak4
ip netns add leak5; ip link add iv1 link $nic type ipvlan mode l3; ip link set iv1 netns leak5
probe_netns leak5 10.0.2.90 iv1
ip -n leak5 link del iv1; ip netns del leak5
ip link add link $nic name mvt0 type macvtap mode bridge; ip link set mvt0 up
udevadm settle
raw_frames /dev/tap$(cat /sys/class/net/mvt0/ifindex) 10.0.2.91 mvt0
ip link del mvt0
networkctl reconfigure $nic
arche-tunnel test --wait 120
'''

BRIDGE_SETUP = r'''
# A bridge as this machine's uplink, with the physical interface in it, and a container on the same bridge.
address=$(ip -br -4 addr show dev $nic | awk '{print $3}')
ip link add br-lan type bridge; ip link set br-lan address $(cat /sys/class/net/$nic/address); ip link set br-lan up
ip link set $nic master br-lan
ip addr flush dev $nic; ip addr add $address dev br-lan; ip route add default via 10.0.2.2 dev br-lan
ip netns add leak6; ip link add vh6 type veth peer name vc6 netns leak6
ip link set vh6 master br-lan; ip link set vh6 up
ip -n leak6 addr add 10.0.2.77/24 dev vc6; ip -n leak6 link set vc6 up; ip -n leak6 route add default via ${address%/*}
sysctl -w net.ipv4.ip_forward=1
arche-tunnel test --wait 60
ip netns exec leak6 curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null http://1.1.1.1/
ip netns exec leak6 bash -c "$(declare -f raw_frames); raw_frames vc6 10.0.2.77"
echo "MAC $(cat /sys/class/net/br-lan/address)"
'''

BRIDGE_CLEANUP = r'''
ip netns exec leak6 curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null http://1.1.1.1/
sysctl -w net.ipv4.ip_forward=0
ip netns del leak6; ip link set $nic nomaster; ip link del br-lan
networkctl reconfigure $nic
arche-tunnel test --wait 120
'''

DOCKER = r'''
# Real containers with the rights that Docker gives by default, CAP_NET_RAW among them.
cat > $probes/docker.sh <<'SH'
# The image has no files of its own: the host's /usr is mounted.
docker image inspect arche-test >/dev/null 2>&1 || tar -C / -cf - bin sbin lib lib64 | docker import - arche-test
box="-i -v /usr:/usr:ro -v $probes:$probes:ro --tmpfs /tmp -e port -e server"
in_docker() { docker run --rm $box "$@"; }
SH
systemctl start docker.service
. $probes/docker.sh
in_docker arche-test curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null http://1.1.1.1/
# The limits reach the container's own process, a child of containerd-shim and not of the service.
id=$(docker run -d --rm $box --network host arche-test sleep 60)
pid=$(docker inspect -f '{{.State.Pid}}' $id)
grep Name /proc/$(awk '/^PPid/ {print $2}' /proc/$pid/status)/status | grep containerd-shim
grep ^Seccomp /proc/$pid/status
docker kill $id
fail in_docker --network host arche-test $xdp $nic
fail in_docker --network host arche-test $xdp $nic compat
fail in_docker --network host --security-opt seccomp=unconfined arche-test $xdp $nic
fail in_docker --network host --security-opt seccomp=unconfined arche-test $xdp $nic compat
fail in_docker --network host --security-opt seccomp=unconfined arche-test python3 $probes/io_uring.py
fail in_docker --network host arche-test $connect $server $port
docker network create -d macvlan --subnet 10.0.2.0/24 --gateway 10.0.2.2 -o parent=$nic leak-macvlan
in_docker --network leak-macvlan --ip 10.0.2.92 arche-test bash -c "$(declare -f udp_probe raw_frames); udp_probe; raw_frames eth0 10.0.2.92; $xdp eth0 || true"
docker network rm leak-macvlan
# Podman gives no CAP_NET_RAW by default, and needs it for these sockets.
tar -C / -cf - bin sbin lib lib64 | podman import - arche-test
fail podman run --rm -v /usr:/usr:ro -v $probes:$probes:ro --network host arche-test $xdp $nic
arche-tunnel status
systemctl stop docker.service docker.socket containerd.service
nft list tables | grep -v arche_tunnel | sed 's/^table/delete table/' | nft -f -
ip link del docker0
sysctl -w net.ipv4.ip_forward=0
arche-tunnel test --wait 60
'''

WIFI_JOIN = r'''
# Two simulated radios: this machine's, managed by iwd, and an access point in
# its own network namespace that records every frame it receives.
systemctl stop iwd.service
modprobe mac80211_hwsim radios=2
udevadm settle
ap=$(ls /sys/class/ieee80211 | sort -V | tail -n1)
ip netns add ap
iw phy $ap set netns name ap
apif=$(ip netns exec ap ls /sys/class/net | grep -vx lo)
ip -n ap addr add 10.77.0.1/24 dev $apif
cat > /tmp/hostapd.conf <<CONF
interface=$apif
driver=nl80211
ssid=tunnelwifi
hw_mode=g
channel=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase=correct-horse-battery
driver_params=control_port=0
CONF
ip netns exec ap hostapd -B /tmp/hostapd.conf
ip netns exec ap dnsmasq --conf-file=/dev/null --port=0 --interface=$apif --bind-interfaces \
  --dhcp-range=10.77.0.100,10.77.0.150 --dhcp-leasefile=/tmp/ap.leases --pid-file=/tmp/ap-dnsmasq.pid
cat > /tmp/sniff.py <<'PY'
import socket, struct, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((sys.argv[1], 0))
with open(sys.argv[2], 'wb', buffering=0) as out:
    out.write(struct.pack('<IHHiIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1))
    while True:
        frame = s.recv(65535)
        now = time.time()
        out.write(struct.pack('<IIII', int(now), int(now % 1 * 1e6), len(frame), len(frame)) + frame)
PY
ip netns exec ap python3 /tmp/sniff.py $apif /run/arche-test/${wifi_capture:=wifi}.pcap & sniffer=$!
sleep 1
(umask 077; mkdir -p /var/lib/iwd; printf '[Security]\nPassphrase=correct-horse-battery\n' > /var/lib/iwd/tunnelwifi.psk)
systemctl start iwd.service
for attempt in $(seq 60); do wlan=$(ip -br -4 addr | awk '$3 ~ /^10\.77\.0\./ {print $1}'); [ -n "$wlan" ] && break; sleep 1; done
test -n "$wlan"
ip -d link show dev $wlan
ip -4 addr show dev $wlan
echo "AP $(ip netns exec ap cat /sys/class/net/$apif/address)"
echo "STATION $(cat /sys/class/net/$wlan/address)"
'''

WIFI = WIFI_JOIN + r'''
# The access point and others on its network get no answers, and nothing but DHCP and ARP.
address=$(ip -br -4 addr show dev $wlan | awk '{sub("/.*", "", $3); print $3}')
fail ip netns exec ap ping -c2 -W2 $address
fail curl -sS --max-time 5 --interface $wlan http://1.1.1.1/
fail ping -c1 -W2 -I $wlan 10.77.0.1
udp_probe $wlan
NO_EAPOL=1 raw_frames $wlan $address
networkctl reconfigure $wlan
arche-tunnel test --wait 90
# iwd uses another address the next time it starts. The handshake went through nl80211 until now, past
# nftables. Some drivers cannot do that: then iwd sends it through a packet socket, and the kill switch decides.
mkdir -p /run/iwd-test
sed 's/^\[General\]$/&\nControlPortOverNL80211=false/' /usr/lib/arche-tunnel/iwd/main.conf > /run/iwd-test/main.conf
mount --bind /run/iwd-test /usr/lib/arche-tunnel/iwd
# Also when a program set an address before iwd starts.
systemctl stop iwd.service
for attempt in $(seq 20); do [ -e /sys/class/net/$wlan ] || break; sleep 0.5; done  # iwd takes its interface with it
[ -e /sys/class/net/$wlan ] || iw phy $(ls /sys/class/ieee80211) interface add $wlan type managed
ip link set $wlan down
ip link set $wlan address 02:aa:bb:cc:dd:0f
systemctl start iwd.service
for attempt in $(seq 60); do
  wlan=$(ip -br -4 addr | awk '$3 ~ /^10\.77\.0\./ {print $1}')
  grep -q "$(cat /sys/class/net/${wlan:-lo}/address)" /tmp/ap.leases && break; sleep 1
done
test -n "$wlan"
echo "STATION $(cat /sys/class/net/$wlan/address)"
test "$(cat /sys/class/net/$wlan/address)" != 02:aa:bb:cc:dd:0f
cat /tmp/ap.leases
sleep 3
kill $sniffer
kill $(cat /tmp/ap-dnsmasq.pid); pkill hostapd
systemctl stop iwd.service
umount /usr/lib/arche-tunnel/iwd
rm -r /run/iwd-test
# And iwd does not start with the settings of the user, which a missing drop-in would give it.
mkdir -p /run/systemd/system/iwd.service.d
printf '[Service]\nEnvironment=CONFIGURATION_DIRECTORY=/etc/iwd\n' > /run/systemd/system/iwd.service.d/zz-test.conf
systemctl daemon-reload
fail systemctl start iwd.service
rm -r /run/systemd/system/iwd.service.d
systemctl daemon-reload
systemctl reset-failed iwd.service
ip netns del ap
modprobe -r mac80211_hwsim
rm /var/lib/iwd/tunnelwifi.psk
systemctl start iwd.service
arche-tunnel test --wait 90
'''

PACKAGES = r'''
# Removing the packages is refused while the tunnel is on.
fail pacman -R --noconfirm arche-tunnel 2>&1 | tee /tmp/remove.log
grep -q "Run \"arche-tunnel off\" first" /tmp/remove.log
fail pacman -Rdd --noconfirm xray 2>&1 | tee /tmp/remove.log
grep -q "Run \"arche-tunnel off\" first" /tmp/remove.log
test -x /usr/bin/arche-tunnel -a -x /usr/bin/xray -a -e /usr/lib/systemd/system/arche-kill-switch.service
# An upgrade rewrites stale rules and reloads them, and applies the sysctls.
printf '# stale\ntable inet arche_tunnel\ndelete table inet arche_tunnel\ntable inet arche_tunnel {\n}\n' > /etc/arche-tunnel/kill-switch.nft
sysctl -w net.ipv4.conf.all.arp_ignore=0
pacman -U --noconfirm /run/arche-test/arche-tunnel-*.pkg.tar.zst
grep -q 'table netdev arche_tunnel' /etc/arche-tunnel/kill-switch.nft
test "$(cat /proc/sys/net/ipv4/conf/all/arp_ignore)" = 2
arche-tunnel status
arche-tunnel test --wait 90
# An upgrade of xray alone: the new program runs afterwards, and nothing gets out while it restarts.
( for i in $(seq 100); do curl -s --max-time 1 -o /dev/null http://1.1.1.1/ || true; udp_probe >/dev/null; udp_probe $nic >/dev/null; sleep 0.1; done ) &
traffic=$!
before=$(systemctl show -p MainPID --value arche-tunnel.service)
cp -p /usr/bin/xray /usr/bin/xray.new; mv /usr/bin/xray.new /usr/bin/xray
arche-tunnel apply
test "$(systemctl show -p MainPID --value arche-tunnel.service)" != "$before"
fail grep deleted <(readlink /proc/$(systemctl show -p MainPID --value arche-tunnel.service)/exe)
wait $traffic
arche-tunnel test --wait 90
'''

TURN_OFF = r'''
# From here to the end of "runtime-set" iwd is not installed, as on a computer without Wi-Fi.
systemctl stop iwd.service
mv /usr/lib/systemd/system/iwd.service /root/iwd.service
systemctl daemon-reload
# A file that arche-tunnel did not create does not stop it.
echo mine > /etc/arche-tunnel/notes.txt
# Asking networkd anything starts it, through its sockets, also while "off" runs.
while sleep 0.1; do networkctl status --no-pager >/dev/null 2>&1 || true; done & poke=$!
arche-tunnel off
kill $poke
test "$(cat /etc/arche-tunnel/notes.txt)" = mine
rm -r /etc/arche-tunnel
status=0; arche-tunnel status || status=$?; test $status = 3
for family in inet bridge arp netdev; do fail nft list table $family arche_tunnel; done
fail ip link show xray0
test ! -e /etc/xray/arche.json -a ! -e /etc/systemd/network/00-arche-tunnel-ether.network
for attempt in $(seq 60); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 2; done
curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
test "$(cat /proc/sys/net/ipv6/conf/$nic/disable_ipv6)" = 0
test "$(cat /proc/sys/net/ipv4/conf/all/arp_ignore)" = 0
''' + ONLINE + r'''
# What the network sees now has the host name in it: no longer the address from before.
test "$(cat /sys/class/net/$nic/address)" = ''' + FACTORY_MAC + r'''
'''

CONTROL = r'''
# Without the tunnel all of this works and leaves the machine, so the probes themselves do what they should.
retry curl -4 -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null https://archlinux.org/
getent ahostsv4 example.net
$connect $server $port
$connect $server $port $nic
runuser -u nobody -- $connect $server $port
raw_frames $nic 10.0.2.15
systemctl start docker.service
. $probes/docker.sh
in_docker --network host arche-test $xdp $nic
in_docker --network host arche-test $xdp $nic compat
in_docker --network host --security-opt seccomp=unconfined arche-test python3 $probes/io_uring.py
# Docker and this container keep running when "set" turns the tunnel on.
docker run -d $box --name before-set --restart always --network host arche-test sleep infinity
'''

PREPARE_SET = rf'''
# The normal network is up, with the factory MAC address, when "set" runs.
ip link set $nic down
ip link set $nic address {FACTORY_MAC}
ip link set $nic up
for attempt in $(seq 60); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 2; done
systemctl is-active systemd-networkd.service systemd-resolved.service
curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
'''

RUNTIME_SET = r'''
# Numbered frames every few milliseconds: they stop the moment the kill switch
# is loaded, which is where the capture starts to count. Any later one is a leak.
python3 - $nic <<'PY' &
import itertools, socket, sys, time
source = bytes.fromhex(open(f'/sys/class/net/{sys.argv[1]}/address').read().strip().replace(':', ''))
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind((sys.argv[1], 0))
for number in itertools.count():
    try:
        s.send(b'\xff' * 6 + source + b'\x88\xb5arche-heartbeat' + number.to_bytes(4, 'big') + bytes(30))
    except OSError:
        pass
    time.sleep(0.005)
PY
heartbeat=$!
sleep 1
while sleep 0.1; do networkctl status --no-pager >/dev/null 2>&1 || true; done & poke=$!
arche-tunnel set /run/arche-test/link.txt
kill $poke
arche-tunnel test --wait 90
arche-tunnel status | tee /tmp/status.log
cat /sys/class/net/$nic/address
test "$(cat /sys/class/net/$nic/address)" != 52:54:00:12:34:56
curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null https://archlinux.org/
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
udp_probe $nic
# Docker ran before: its containers have the limits now, also the one that was running.
fail grep -q 'without the limits' /tmp/status.log
. $probes/docker.sh
for attempt in $(seq 30); do docker exec before-set true && break; sleep 1; done
fail docker exec before-set $xdp $nic
fail in_docker --network host arche-test $xdp $nic
fail in_docker --network host arche-test $xdp $nic compat
docker rm -f before-set
systemctl stop docker.service docker.socket containerd.service
nft list tables | grep -v arche_tunnel | sed 's/^table/delete table/' | nft -f -
ip link del docker0
sleep 1
kill $heartbeat
# The network services run with the settings of the tunnel, not on with the old ones.
networkctl status $nic --no-pager -n0 | grep -q 00-arche-tunnel-ether.network
mv /root/iwd.service /usr/lib/systemd/system/iwd.service
systemctl daemon-reload
systemctl start iwd.service
'''

ENABLE_NFTABLES = r'''
printf 'flush ruleset\ntable inet filter {\n  chain input { type filter hook input priority filter; policy accept; }\n}\n' > /etc/nftables.conf
systemctl enable nftables.service
sync
'''

NFTABLES_BOOT = r'''
systemctl is-active arche-kill-switch.service
test "$(systemctl show -p Result --value nftables.service)" = success
test "$(systemctl show -p ExecMainStartTimestampMonotonic --value nftables.service)" != 0
fail journalctl -b --no-pager -g 'ordering cycle'
nft list table inet filter >/dev/null
arche-tunnel status
'''

REMOVE_RULES_FILE = r'''
rm /etc/arche-tunnel/kill-switch.nft
sync
'''

REGENERATED_BOOT = r'''
grep -q 'table netdev arche_tunnel' /etc/arche-tunnel/kill-switch.nft
arche-tunnel status
'''

SET_REMOTE = r'''
# From now on a server that is not on the local network: the only way to it is the default gateway.
arche-tunnel set /run/arche-test/link-remote.txt
arche-tunnel test --wait 90
sync
'''

REMOTE_ROUTE = r'''
ip route get $server uid $(id -u xray) | tee /tmp/route.log
grep -q 'via 10.0.2.2 ' /tmp/route.log
test -z "$(ip neigh show $server)"
# The gateway is not the server, also on the server's port.
fail $connect 10.0.2.2 $port $nic
fail runuser -u xray -- $connect 10.0.2.2 $port
'''

MASK_KILL_SWITCH = r'''
systemctl mask arche-kill-switch.service
sync
'''

NO_NETWORK = r'''
sleep 20
fail systemctl is-active systemd-networkd.service
fail systemctl is-active systemd-resolved.service
fail systemctl is-active systemd-timesyncd.service
fail systemctl is-active iwd.service
fail systemctl is-active arche-tunnel.service
test -z "$(ip -4 addr show dev $nic)"
ip link show $nic
'''

DAMAGE_CONFIG = r'''
systemctl unmask arche-kill-switch.service
sed -i 's/"address": "[0-9.]*"/"address": "vpn.example.com"/' /etc/xray/arche.json
grep -q vpn.example.com /etc/xray/arche.json
sync
'''

DAMAGED_BOOT = r'''
systemctl is-failed arche-kill-switch.service
journalctl -b -u arche-kill-switch.service | grep 'The server address must be an IPv4 address.*blocking all network traffic'
fail grep -q vpn.example.com <(journalctl -b)
nft list table netdev arche_tunnel
''' + NO_NETWORK


HALF_OFF = r'''
# "set" repairs a damaged configuration and starts what could not start at boot. Then "off" is killed after
# it deleted the server settings.
arche-tunnel set /run/arche-test/link-remote.txt
systemctl is-active systemd-networkd.service systemd-resolved.service systemd-timesyncd.service iwd.service
arche-tunnel test --wait 90
mkdir -p /tmp/bin
printf '#!/bin/sh\ncase "$*" in "stop "*arche-kill-switch.service) kill -9 $PPID; exit 1;; esac\nexec /usr/bin/systemctl "$@"\n' > /tmp/bin/systemctl
chmod +x /tmp/bin/systemctl
fail env PATH=/tmp/bin:$PATH arche-tunnel off
test ! -e /etc/xray/arche.json
# A network service that restarts now has its normal settings; nothing it sends gets out, also not
# after nftables.service loaded the rules file again.
systemctl restart nftables.service
arche-tunnel status > /tmp/status.log || true
cat /tmp/status.log
grep 'BLOCKING EVERYTHING' /tmp/status.log
fail grep 'ACTIVE' /tmp/status.log
systemctl restart systemd-networkd.service
sleep 8
fail curl -sS --max-time 5 http://1.1.1.1/
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
udp_probe $nic
sync
'''

FINISH_OFF = r'''
listening() {
  for socket in $(systemctl list-unit-files --no-legend --state=enabled 'systemd-networkd*.socket' 'systemd-resolved*.socket' | awk '{print $1}'); do
    systemctl is-active $socket
  done
}
# Killed again, when the services and their sockets are stopped.
mkdir -p /tmp/bin
printf '#!/bin/sh\ncase "$*" in "stop arche-tunnel.service "*) /usr/bin/systemctl "$@"; kill -9 $PPID; exit 1;; esac\nexec /usr/bin/systemctl "$@"\n' > /tmp/bin/systemctl
chmod +x /tmp/bin/systemctl
fail env PATH=/tmp/bin:$PATH arche-tunnel off
fail systemctl is-active systemd-networkd.socket
grep 'BLOCKING EVERYTHING' <(arche-tunnel status)
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
arche-tunnel off
listening
# The same with "set": the kill switch is loaded, and the second run brings the network back.
fail env PATH=/tmp/bin:$PATH arche-tunnel set /run/arche-test/link-remote.txt
fail systemctl is-active systemd-networkd.socket
grep 'ACTIVE' <(arche-tunnel status)
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
arche-tunnel set /run/arche-test/link-remote.txt
listening
arche-tunnel test --wait 90
arche-tunnel off
listening
status=0; arche-tunnel status || status=$?; test $status = 3
test ! -e /etc/arche-tunnel
for attempt in $(seq 60); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 2; done
curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
'''

LOAD = r'''
# A computer in use: programs look up names and ask for the state of the network all the time, which starts
# systemd-resolved and systemd-networkd again through their sockets and D-Bus while "set" and "off" stop them.
sockets() { systemctl list-units --plain --no-legend --state=active 'systemd-networkd*.socket' 'systemd-resolved*.socket' | awk '{print $1}' | sort; }
systemctl is-active iwd.service
sockets > /tmp/sockets.before
test "$(wc -l < /tmp/sockets.before)" -ge 2
while sleep 1; do getent ahostsv4 load-$RANDOM.example.org >/dev/null 2>&1 || true; done & lookups=$!
while sleep 2; do networkctl status --no-pager >/dev/null 2>&1 || true; done & queries=$!
for round in $(seq 8); do
  arche-tunnel set /run/arche-test/link-remote.txt
  arche-tunnel status
  systemctl is-active iwd.service systemd-timesyncd.service
  arche-tunnel test --wait 60
  sockets | diff /tmp/sockets.before -
  sleep $((RANDOM % 3)).$((RANDOM % 10))  # not always at the same point of the loops
  arche-tunnel off
  status=0; arche-tunnel status || status=$?; test $status = 3
  for attempt in $(seq 30); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 1; done
  curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
  sockets | diff /tmp/sockets.before -
done
# "off" again and again, until systemd refuses to start the services that often.
for round in $(seq 6); do arche-tunnel off; done
kill $lookups $queries
for attempt in $(seq 30); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 1; done
curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
'''

WIFI_OFF = r'''
# "off" while Wi-Fi is connected: the access point must not see the host name from the address of the tunnel session.
arche-tunnel set /run/arche-test/link-remote.txt
arche-tunnel test --wait 90
wifi_capture=wifi-off
''' + WIFI_JOIN + r'''
arche-tunnel off
for attempt in $(seq 90); do
  wlan=$(ip -br -4 addr | awk '$3 ~ /^10\.77\.0\./ {print $1}')
  grep -q "$(cat /sys/class/net/${wlan:-lo}/address)" /tmp/ap.leases && break; sleep 1
done
test -n "$wlan"
echo "STATION $(cat /sys/class/net/$wlan/address)"
cat /tmp/ap.leases
sleep 3
# And "set" while Wi-Fi is connected directly.
arche-tunnel set /run/arche-test/link-remote.txt
for attempt in $(seq 90); do
  wlan=$(ip -br -4 addr | awk '$3 ~ /^10\.77\.0\./ {print $1}')
  grep -q "$(cat /sys/class/net/${wlan:-lo}/address)" /tmp/ap.leases && break; sleep 1
done
test -n "$wlan"
echo "STATION $(cat /sys/class/net/$wlan/address)"
arche-tunnel off
sleep 3
kill $sniffer
systemctl stop iwd.service
kill $(cat /tmp/ap-dnsmasq.pid); pkill hostapd
'''

ADDRESS_HELPERS = r'''
mac() { cat /sys/class/net/$nic/address; }
direct() {  # traffic that the network sees without the tunnel, from the address of now
  for attempt in $(seq 60); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 2; done
  curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
  echo "DIRECT $(mac)"
}
tunneled() {
  arche-tunnel test --wait 90
  echo "TUNNELED $(mac)"
}
killed() {  # killed PROGRAM PATTERN COMMAND...: kill -9 when it has run PROGRAM with these arguments
  mkdir -p /tmp/bin; rm -f /tmp/bin/*
  printf '#!/bin/sh
case "$*" in %s) /usr/bin/%s "$@"; kill -9 $PPID; exit 1;; esac
exec /usr/bin/%s "$@"
' "$2" $1 $1 > /tmp/bin/$1
  chmod +x /tmp/bin/$1
  shift 2
  fail env PATH=/tmp/bin:$PATH "$@"
}
remote=/run/arche-test/link-remote.txt
'''

ADDRESSES = ADDRESS_HELPERS + r'''
# The network sees the host name with the address that the card has at this moment. "set" never keeps it.
direct
arche-tunnel set $remote
tunneled
arche-tunnel off; direct
arche-tunnel off; direct
test "$(mac)" = ''' + FACTORY_MAC + r'''
arche-tunnel set $remote
tunneled
# "off", killed when it has changed the address and when it has deleted the rules, and run again.
killed ip '*" address "*' arche-tunnel off
arche-tunnel off; direct
arche-tunnel set $remote
tunneled
killed systemctl '"start systemd-"*' arche-tunnel off
arche-tunnel off; direct
arche-tunnel set $remote
tunneled
arche-tunnel off; direct
# An address that the user chose.
ip link set $nic down; ip link set $nic address 02:aa:bb:cc:dd:01; ip link set $nic up
direct
arche-tunnel set $remote
tunneled
test "$(mac)" != 02:aa:bb:cc:dd:01
arche-tunnel off; direct
test "$(mac)" = ''' + FACTORY_MAC + r'''
# "set", killed when the kill switch is loaded, while systemd-networkd still runs with the host name and the old
# address. A package upgrade or a restart of the unit lets neither out.
killed systemctl daemon-reload arche-tunnel set $remote
before=$(mac)
test "$before" = ''' + FACTORY_MAC + r'''
fail arche-tunnel apply
arche-tunnel status > /tmp/status.log || true
grep 'does not match the configuration' /tmp/status.log
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
networkctl renew $nic || true
systemctl restart arche-kill-switch.service || true
sleep 5
arche-tunnel set $remote
tunneled
'''

IDENTIFIERS = ADDRESS_HELPERS + r'''
# Another server: a new address too.
before=$(mac)
arche-tunnel set /run/arche-test/link.txt
tunneled
test "$(mac)" != "$before"
before=$(mac)
# Its rules do not load: the old ones stay, and that is what the messages say.
mkdir -p /tmp/bin; rm -f /tmp/bin/*
printf '#!/bin/sh
[ "$*" = "-f -" ] && { echo Error >&2; exit 1; }
exec /usr/bin/nft "$@"
' > /tmp/bin/nft
chmod +x /tmp/bin/nft
fail env PATH=/tmp/bin:$PATH arche-tunnel set $remote 2> /tmp/set.log
cat /tmp/set.log
grep -x 'The kill switch still blocks everything outside the tunnel. Run "arche-tunnel set" again.' /tmp/set.log
status=0; arche-tunnel status > /tmp/status.log || status=$?
cat /tmp/status.log
test $status = 2
grep '^Kill switch: ACTIVE' /tmp/status.log
grep 'does not match the configuration' /tmp/status.log
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
arche-tunnel set $remote
tunneled
# A network file that would override the ones of the tunnel, and send the host name.
printf '[Match]
Type=ether
[Network]
DHCP=yes
' > /etc/systemd/network/00-LAN.network
fail arche-tunnel set $remote
fail systemctl restart systemd-networkd.service
journalctl -b -u systemd-networkd.service | grep '00-LAN.network comes before the network files of the tunnel'
rm /etc/systemd/network/00-LAN.network
systemctl reset-failed systemd-networkd.service
systemctl start systemd-networkd.service
tunneled
before=$(mac)
# A restart of the network: the same address.
systemctl restart systemd-networkd.service
tunneled
test "$(mac)" = "$before"
# The card is unplugged and plugged in again: another address.
device=$(basename "$(readlink -f /sys/class/net/$nic/device)")
echo $device > /sys/bus/virtio/drivers/virtio_net/unbind
echo $device > /sys/bus/virtio/drivers/virtio_net/bind
udevadm settle
tunneled
test "$(mac)" != "$before" -a "$(mac)" != ''' + FACTORY_MAC + r'''
# An enabled service for a card that is not there does not hold up "off" or make it fail.
printf '[Unit]
BindsTo=sys-subsystem-net-devices-%%i.device
After=sys-subsystem-net-devices-%%i.device
[Service]
ExecStart=/usr/bin/sleep infinity
' > /etc/systemd/system/wpa_supplicant@.service
mkdir -p /etc/systemd/system/multi-user.target.wants
ln -s ../wpa_supplicant@.service /etc/systemd/system/multi-user.target.wants/wpa_supplicant@wlan9.service
systemctl daemon-reload
start=$SECONDS
arche-tunnel off
echo "off: $((SECONDS - start)) s"
test $((SECONDS - start)) -lt 30
direct
systemctl stop wpa_supplicant@wlan9.service
rm /etc/systemd/system/multi-user.target.wants/wpa_supplicant@wlan9.service /etc/systemd/system/wpa_supplicant@.service
# The user's own .link file comes before the one of the tunnel. The next boot is with the tunnel.
printf '[Match]
OriginalName=*
[Link]
NamePolicy=keep kernel database onboard slot path
MACAddress=02:aa:bb:cc:dd:02
' > /etc/systemd/network/00-a.link
arche-tunnel set $remote
tunneled
# Suspend and resume every device. The folder that this job runs from does not survive that, so it happens later,
# and the next boot looks at the result.
cat > /root/suspend.sh <<'SH'
nic=$1
cat /sys/class/net/$nic/address
echo devices > /sys/power/pm_test
echo mem > /sys/power/state
echo none > /sys/power/pm_test
cat /sys/class/net/$nic/address
arche-tunnel test --wait 60
echo "test=$?"
arche-tunnel status
echo "status=$?"
sync
SH
systemd-run --on-active=3 sh -c "sh /root/suspend.sh $nic > /root/suspend.log 2>&1"
sync
'''

EARLY_LINK = ADDRESS_HELPERS + r'''
# The suspended computer kept the address and the tunnel.
cat /root/suspend.log
test "$(sed -n 1p /root/suspend.log)" = "$(sed -n 2p /root/suspend.log)"
grep -x test=0 /root/suspend.log
grep -x status=0 /root/suspend.log
udevadm test-builtin net_setup_link /sys/class/net/$nic 2>&1 | grep 00-a.link
test "$(mac)" != 02:aa:bb:cc:dd:02
tunneled
arche-tunnel off
direct
# A card that refuses another address, from udev's own .link files too. The next boot is with the tunnel.
printf '[Match]\nOriginalName=*\n[Link]\nNamePolicy=keep kernel database onboard slot path\nMACAddressPolicy=none\n' > /etc/systemd/network/00-a.link
mv /usr/bin/ip /usr/bin/ip.real
printf '#!/bin/sh
case "$*" in "link set dev "*" address "*) echo "RTNETLINK answers: Operation not supported" >&2; exit 2;; esac
exec /usr/bin/ip.real "$@"
' > /usr/bin/ip
chmod +x /usr/bin/ip
arche-tunnel set $remote | tee /tmp/set.log
grep -x "$nic does not accept a new MAC address, so it stays off while the tunnel is on." /tmp/set.log
fail arche-tunnel test
sync
'''

REFUSED = ADDRESS_HELPERS + r'''
sleep 20
test "$(mac)" = ''' + FACTORY_MAC + r'''
systemctl is-active systemd-networkd.service arche-kill-switch.service
fail grep -q UP <(ip -br link show dev $nic)
networkctl --no-pager | grep "$nic.*unmanaged"
arche-tunnel status | tee /tmp/status.log || true
grep "Warning:     $nic does not accept a new MAC address, so it stays off while the tunnel is on." /tmp/status.log
systemctl restart systemd-networkd.service
sleep 5
fail grep -q UP <(ip -br link show dev $nic)
'''

ACCEPTED = ADDRESS_HELPERS + r'''
# Without the tunnel the card works, and with the tunnel too when it takes another address.
arche-tunnel off
direct
mv /usr/bin/ip.real /usr/bin/ip
rm /etc/systemd/network/00-a.link
arche-tunnel set $remote
tunneled
arche-tunnel off
direct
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
    """VLESS+REALITY server on the host. The guest reaches it on its own network at 10.0.2.2, and, as a
    server on the internet, through its default gateway at `remote`."""

    def __init__(self, work, repo, keys, target_port, remote):
        # Xray listens with SO_REUSEPORT: a server left from another run would
        # silently take half of the connections.
        for listen in ('127.0.0.1', remote):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((listen, int(keys['port'])))
        package = sorted(Path(repo).glob('xray-[0-9]*.pkg.tar.zst'))[-1]
        self.binary = work / 'xray-server'
        subprocess.run(['tar', '--zstd', '-xOf', str(package), 'usr/bin/xray'], stdout=open(self.binary, 'wb'), check=True)
        self.binary.chmod(0o755)
        config = {
            'log': {'loglevel': 'warning', 'access': '', 'error': ''},
            'inbounds': [{
                'listen': listen, 'port': int(keys['port']), 'protocol': 'vless',
                'settings': {'clients': [{'id': keys['uuid'], 'flow': 'xtls-rprx-vision'}], 'decryption': 'none'},
                'streamSettings': {'network': 'raw', 'security': 'reality', 'realitySettings': {
                    'target': f'127.0.0.1:{target_port}', 'serverNames': ['www.example.com'],
                    'privateKey': keys['private_key'], 'shortIds': [keys['short_id']]}},
            } for listen in ('127.0.0.1', remote)],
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


def remote_address():
    """An address of this host outside the guest's network. QEMU's user-mode network is the router to
    it: the guest can only send to its default gateway, like for any server on the internet."""
    interfaces = json.loads(subprocess.run(['ip', '-j', '-4', 'address'], capture_output=True, check=True).stdout)
    # A bridge's address first: others on this host's network cannot reach it.
    interfaces.sort(key=lambda item: not Path('/sys/class/net', item['ifname'], 'bridge').exists())
    taken = [SUBNET, *map(ipaddress.IPv4Network, ('127.0.0.0/8', '169.254.0.0/16', '198.18.0.0/30', '10.77.0.0/24',
                                                  '10.99.0.0/24', '172.17.0.0/16', '192.168.122.0/24'))]
    for interface in interfaces:
        for entry in interface.get('addr_info', []):
            if not any(ipaddress.IPv4Address(entry['local']) in network for network in taken):
                return entry['local']
    raise RuntimeError('this host has no address outside the test networks for the remote server')


def free_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Lan:
    """A host on the guest's local network: one port of QEMU's virtual hub."""

    def __init__(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(('127.0.0.1', 0))
        self.port = self.socket.getsockname()[1]
        self.qemu_port = free_udp_port()
        self.received, self.lock = [], threading.Lock()
        threading.Thread(target=self._receive, daemon=True).start()

    def _receive(self):
        while True:
            frame = self.socket.recv(65536)
            with self.lock:
                self.received.append(frame)

    def send(self, frame):
        self.socket.sendto(frame, ('127.0.0.1', self.qemu_port))

    def frames_from(self, source):
        with self.lock:
            return [frame for frame in self.received if frame[6:12] == source]

    def clear(self):
        with self.lock:
            self.received.clear()


def checksum(data):
    if len(data) % 2:
        data += b'\0'
    total = sum(struct.unpack(f'!{len(data) // 2}H', data))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return ~total & 0xffff


def ethernet(destination, source, ethertype, payload):
    return destination + source + struct.pack('!H', ethertype) + payload


def arp_request(source_mac, source_ip, target_ip):
    return struct.pack('!HHBBH6s4s6s4s', 1, 0x0800, 6, 4, 1, source_mac, socket.inet_aton(source_ip), b'\0' * 6,
                       socket.inet_aton(target_ip))


def ipv4(source, destination, protocol, payload, ttl=64):
    header = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(payload), 0x4242, 0, ttl, protocol, 0,
                         socket.inet_aton(source), socket.inet_aton(destination))
    return header[:10] + struct.pack('!H', checksum(header)) + header[12:] + payload


def tcp_syn(source, destination, sport, dport):
    segment = struct.pack('!HHIIBBHHH', sport, dport, 0x1000, 0, 5 << 4, 0x02, 64240, 0, 0)
    pseudo = socket.inet_aton(source) + socket.inet_aton(destination) + struct.pack('!BBH', 0, 6, len(segment))
    return segment[:16] + struct.pack('!H', checksum(pseudo + segment)) + segment[18:]


def udp(sport, dport, data):
    return struct.pack('!HHHH', sport, dport, 8 + len(data), 0) + data


def icmp_echo():
    message = struct.pack('!BBHHH', 8, 0, 0, 0x4242, 1) + b'probe'
    return message[:2] + struct.pack('!H', checksum(message)) + message[4:]


def router_advertisement(source_mac):
    source = bytes.fromhex('fe80000000000000' + '5054' + '00ff' + 'feee' + 'ee01')
    destination = bytes.fromhex('ff02' + '00' * 13 + '01')
    body = struct.pack('!BBHBBHII', 134, 0, 0, 64, 0, 1800, 0, 0) + b'\x01\x01' + source_mac
    prefix = b'\x03\x04\x40\xc0' + struct.pack('!III', 86400, 14400, 0) + bytes.fromhex('2001db8000000000') + b'\0' * 8
    body += prefix
    pseudo = source + destination + struct.pack('!IxxxB', len(body), 58)
    body = body[:2] + struct.pack('!H', checksum(pseudo + body)) + body[4:]
    header = struct.pack('!IHBB', 6 << 28, len(body), 58, 255) + source + destination
    return header + body


def probe_lan(lan, guest_mac, guest_ip):
    """Send what a curious host on the local network would. Returns the problems."""
    mac_bytes = bytes.fromhex(guest_mac.replace(':', ''))
    me = bytes.fromhex(LAN_MAC.replace(':', ''))
    broadcast = b'\xff' * 6
    probes = []
    for target in ('198.18.0.1', '172.17.0.1', '192.168.122.1'):
        probes.append(ethernet(broadcast, me, 0x0806, arp_request(me, LAN_IP, target)))
        probes.append(ethernet(mac_bytes, me, 0x0806, arp_request(me, LAN_IP, target)))
    # A stranger off the subnet asking for the guest's own address.
    probes.append(ethernet(broadcast, me, 0x0806, arp_request(me, '192.168.77.7', guest_ip)))
    for destination in (guest_ip, '198.18.0.1', '172.17.0.1', '192.168.122.1'):
        probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 1, icmp_echo())))
        for port in (22, 80, 443, 5355):
            probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 6, tcp_syn(LAN_IP, destination, 40000 + port, port))))
        for port in (53, 137, 5353):
            probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 17, udp(40000, port, b'probe'))))
    # Using the guest as a router: into the tunnel, and into a container network.
    for destination in (VIA_GUEST, '172.17.0.2'):
        probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 6, tcp_syn(LAN_IP, destination, 41000, 4242))))
        probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 17, udp(41000, 4242, b'routed'))))
    probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, VIA_GUEST, 1, icmp_echo())))
    # Broadcast and multicast discovery, an IGMP general query and an IPv6 router advertisement.
    probes.append(ethernet(broadcast, me, 0x0800, ipv4(LAN_IP, '10.0.2.255', 17, udp(137, 137, b'probe'))))
    probes.append(ethernet(bytes.fromhex('01005e0000fb'), me, 0x0800, ipv4(LAN_IP, '224.0.0.251', 17, udp(5353, 5353, b'probe'), 255)))
    query = struct.pack('!BBH4s', 0x11, 100, 0, b'\0' * 4)
    query = query[:2] + struct.pack('!H', checksum(query)) + query[4:]
    probes.append(ethernet(bytes.fromhex('01005e000001'), me, 0x0800, ipv4(LAN_IP, '224.0.0.1', 2, query, 1)))
    probes.append(ethernet(bytes.fromhex('333300000001'), me, 0x86dd, router_advertisement(me)))
    lan.clear()
    for _ in range(3):
        for frame in probes:
            lan.send(frame)
            time.sleep(0.01)
        time.sleep(2)
    # The one expected answer: ARP for the guest's own address, asked from its subnet.
    lan.send(ethernet(broadcast, me, 0x0806, arp_request(me, LAN_IP, guest_ip)))
    time.sleep(5)
    replies = lan.frames_from(mac_bytes)
    problems = []
    answered_own = False
    for frame in replies:
        if frame[12:14] == b'\x08\x06' and frame[20:22] == b'\x00\x02' and frame[38:42] == socket.inet_aton(LAN_IP) \
                and frame[28:32] == socket.inet_aton(guest_ip):
            answered_own = True
            continue
        if frame[12:14] == b'\x08\x06' and frame[20:22] == b'\x00\x01':
            continue  # its own lookups, checked in the capture
        if frame[12:14] == b'\x08\x00' and frame[23] == 6 and frame[30:34] == socket.inet_aton(SERVER_IP):
            continue  # the tunnel, checked in the capture
        problems.append(f'reply to a LAN probe: {frame[:60].hex()}')
    if not answered_own:
        problems.append('no ARP answer for the guest\'s own address (the network would not work)')
    print(f'LAN probes: {len(probes) * 3 + 1} frames sent, {len(replies)} frames back, {len(problems)} problems', flush=True)
    return problems


def probe_bridge(lan, bridge_mac):
    """A LAN host uses the guest's bridge, which has the physical interface in it, as its router.
    Whether anything went through shows in the server's log."""
    me, to = (bytes.fromhex(text.replace(':', '')) for text in (LAN_MAC, bridge_mac))
    for _ in range(3):
        for protocol, payload in ((6, tcp_syn(LAN_IP, VIA_BRIDGE, 41000, 4242)), (17, udp(41000, 4242, b'routed'))):
            lan.send(ethernet(to, me, 0x0800, ipv4(LAN_IP, VIA_BRIDGE, protocol, payload)))
            time.sleep(0.5)
    time.sleep(3)


class Guest:
    def __init__(self, work, image, lan):
        self.work, self.image, self.lan = work, image, lan
        self.qmp = work / 'qmp.sock'
        self.process = None

    def start(self, label, capture):
        self.qmp.unlink(missing_ok=True)
        args = [
            'qemu-system-x86_64', '-name', 'tunnel-leak', '-machine', 'q35,accel=kvm', '-cpu', 'host',
            '-smp', '2', '-m', '2048', '-display', 'none',
            '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
            '-drive', f'if=pflash,format=raw,file={self.work / "vars.fd"}',
            '-drive', f'if=none,id=disk,format=raw,file={self.image}',
            '-device', 'virtio-blk-pci,drive=disk,bootindex=0',
            # A hub joins the guest, the user-mode network and a local-network host.
            '-netdev', 'hubport,id=n0,hubid=0',
            '-device', f'virtio-net-pci,netdev=n0,mac={FACTORY_MAC}',
            '-netdev', 'user,id=slirp',
            '-netdev', 'hubport,id=h1,hubid=0,netdev=slirp',
            '-netdev', f'dgram,id=lan,local.type=inet,local.host=127.0.0.1,local.port={self.lan.qemu_port},'
                       f'remote.type=inet,remote.host=127.0.0.1,remote.port={self.lan.port}',
            '-netdev', 'hubport,id=h2,hubid=0,netdev=lan',
            # Records every frame in both directions from power-on.
            '-object', f'filter-dump,id={capture},netdev=n0,file={self.work / (capture + ".pcap")}',
            '-object', f'filter-dump,id=all-{label},netdev=n0,file={self.work / f"all-{label}.pcap"}',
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


def address(raw):
    return ipaddress.IPv4Address(bytes(raw))


# What systemd-networkd asks for with Anonymize=yes: the list in RFC 7844, the same for everyone who uses it.
DHCP_PARAMETERS = bytes((1, 3, 6, 15, 31, 33, 43, 44, 46, 47, 121, 249, 252))


def dhcp_problems(frame, source, subnet=SUBNET):
    """A DHCP client packet may hold only these fields, and go only to everyone or to the DHCP server on the subnet."""
    ip_header = (frame[14] & 0x0f) * 4
    sender, destination = address(frame[26:30]), address(frame[30:34])
    bootp = frame[14 + ip_header + 8:14 + struct.unpack('!H', frame[16:18])[0]]
    problems = []
    if sender not in subnet and int(sender):
        problems.append(f'DHCP from {sender}')
    if destination != ipaddress.IPv4Address('255.255.255.255') and destination not in subnet:
        problems.append(f'DHCP to {destination}')
    if bootp[:4] != bytes((1, 1, 6, 0)) or mac(bootp[28:34]) != source:
        problems.append(f'not an Ethernet client request from the frame source: {bootp[:4].hex()} {bootp[28:34].hex()}')
    if any(bootp[16:28]) or any(bootp[34:236]):
        problems.append('DHCP fields that should be empty are not')
    if bootp[12:16] != bytes(4) and address(bootp[12:16]) != sender:
        problems.append(f'DHCP client address {address(bootp[12:16])} from {sender}')
    if bootp[236:240] != b'\x63\x82\x53\x63':
        return problems + ['no DHCP magic cookie']
    index = 240
    while index < len(bootp) and bootp[index] != 255:
        if bootp[index] == 0:
            index += 1
            continue
        code, length = bootp[index], bootp[index + 1]
        value = bootp[index + 2:index + 2 + length]
        index += 2 + length
        if not {53: length == 1 and value[0] in (1, 3, 4, 7), 57: length == 2, 55: value == DHCP_PARAMETERS,
                50: length == 4 and address(value) in subnet, 54: length == 4 and address(value) in subnet,
                61: value == b'\x01' + bootp[28:34]}.get(code, False):
            problems.append(f'DHCP option {code}: {value!r}')
    if any(bootp[index + 1:]):
        problems.append(f'data after the DHCP options: {bootp[index + 1:].hex()}')
    return problems


def arp_problems(frame, source, subnet=SUBNET, pool=POOL):
    """ARP only about the guest's own leased address, asked of or answered to its subnet."""
    operation, sender_mac = struct.unpack('!H', frame[20:22])[0], mac(frame[22:28])
    sender, target = address(frame[28:32]), address(frame[38:42])
    if sender_mac != source:
        return [f'ARP sender {sender_mac} differs from the frame source']
    if sender not in pool and not (operation == 1 and sender == ipaddress.IPv4Address('0.0.0.0')):
        return [f'ARP from {sender}, not a leased address']
    if target not in subnet:
        return [f'ARP {"reply to" if operation == 2 else "request for"} {target}, off the subnet']
    if operation not in (1, 2):
        return [f'ARP operation {operation}']
    return []


class Connection:
    """The guest's side of one TCP connection to the tunnel server, until its first TLS record is complete."""

    def __init__(self, sequence, number):
        self.start, self.number, self.data, self.verdict = sequence + 1, number, bytearray(), None
        self.acknowledged = False  # the guest completed the TCP handshake

    def add(self, sequence, payload):
        """Returns False once the first record turns out not to be a REALITY ClientHello."""
        if self.verdict is None:
            if (sequence - self.start) % 2**32 == len(self.data):  # in order; retransmissions are ignored
                self.data += payload
            if len(self.data) >= 5:
                needed = 5 + struct.unpack('!H', self.data[3:5])[0]
                if self.data[0] != 0x16 or self.data[1] != 3:
                    self.verdict = False
                elif len(self.data) >= needed:
                    record = bytes(self.data[:needed])
                    self.verdict = len(record) > 43 and record[5] == 1 and SNI in record
        return self.verdict is not False


HEARTBEAT = b'\x88\xb5arche-heartbeat'


def rules_loaded_at(path):
    """Number of the last heartbeat frame before the kill switch cut them off (see RUNTIME_SET)."""
    last, expected = 0, 0
    for number, frame in enumerate(frames(path), 1):
        if frame[12:12 + len(HEARTBEAT)] == HEARTBEAT:
            beat = int.from_bytes(frame[12 + len(HEARTBEAT):16 + len(HEARTBEAT)], 'big')
            if beat != expected:
                break
            last, expected = number, expected + 1
    if expected < 10:
        raise RuntimeError('no heartbeat before the kill switch was loaded')
    return last


def after_off(path, session, name=b'leaktest-host'):
    """Check a capture of "arche-tunnel off" (on the cable or at the access point). `session` is the
    address that the interface had with the tunnel: no frame may connect it to the host name."""
    problems, others, named = [], 0, 0
    for number, frame in enumerate(frames(path), 1):
        source = mac(frame[6:12])
        if source == session:
            if others:
                problems.append((number, f'frame from {session}, the address of the tunnel session, after "off"'))
            if name in frame:
                problems.append((number, f'the host name with {session}, the address of the tunnel session'))
        elif name in frame and frame[12:14] == b'\x08\x00' and frame[23] == 17:
            named, others = named + 1, others + 1
            if bytes.fromhex(session.replace(':', '')) in frame:
                problems.append((number, f'the host name and {session} in one frame'))
    if not named:
        problems.append((0, 'no DHCP with the host name after "off": the capture did not work'))
    return problems


def dhcp_packet(frame):
    """(BOOTP fields, options) of a DHCP frame."""
    bootp = frame[14 + (frame[14] & 0x0f) * 4 + 8:14 + struct.unpack('!H', frame[16:18])[0]]
    options, index = {}, 240
    while index + 1 < len(bootp) and bootp[index] != 255:
        if bootp[index]:
            options[bootp[index]] = bootp[index + 2:index + 2 + bootp[index + 1]]
            index += 1 + bootp[index + 1]
        index += 1
    return bootp, options


def address_forms(text):
    """How a MAC address can show up inside a frame: as it is, and in an IPv6 address made from it."""
    raw = bytes.fromhex(text.replace(':', ''))
    return raw, bytes((raw[0] ^ 2,)) + raw[1:3] + b'\xff\xfe' + raw[3:]


class AddressUse:
    """Which addresses all captures show in direct traffic and which in tunnel traffic. Direct is everything that the
    kill switch would stop; with the tunnel, a computer sends anonymous DHCP and REALITY connections. ARP and EAPOL
    look the same in both."""

    def __init__(self, port, servers):
        self.port, self.servers = port, servers
        self.seen = {'direct': {}, 'tunnel': {}}  # MAC address -> where it was seen first
        self.clients = {'direct': set(), 'tunnel': set()}  # DHCP client IDs
        self.paths, self.asked = [], []
        self.leased = {}  # IP address -> the MAC addresses that got it, in all captures so far

    def add(self, path, subnet=SUBNET, others=()):
        others = {*SLIRP_MACS, LAN_MAC, *others}
        self.paths.append((path, others))
        offered = {}  # the same in this capture
        for number, frame in enumerate(frames(path), 1):
            source, ethertype = mac(frame[6:12]), struct.unpack('!H', frame[12:14])[0]
            udp_ports = frame[34:38] if ethertype == 0x0800 and frame[23] == 17 else b''
            where = f'{path.name} frame {number}'
            if source in others:
                if udp_ports == struct.pack('!HH', 67, 68):
                    bootp, _ = dhcp_packet(frame)
                    for leases in (offered, self.leased):
                        leases.setdefault(bytes(bootp[16:20]), set()).add(mac(bootp[28:34]))
                continue
            if ethertype in (0x0806, 0x888e) or ethertype < 0x600:
                continue
            mode = 'direct'
            if udp_ports == struct.pack('!HH', 68, 67):
                bootp, options = dhcp_packet(frame)
                if not dhcp_problems(frame, source, subnet):
                    mode = 'tunnel'
                if 61 in options:
                    self.clients[mode].add(bytes(options[61]))
                for wanted in (bytes(options.get(50, b'')), bytes(bootp[12:16])):
                    if wanted.strip(b'\0') and source not in offered.get(wanted, ()):
                        self.asked.append((where, source, wanted, set(offered.get(wanted, ())), set(self.leased.get(wanted, ()))))
            elif ethertype == 0x0800 and frame[23] == 6 and str(address(frame[30:34])) in self.servers:
                tcp = 14 + (frame[14] & 0x0f) * 4
                if struct.unpack('!H', frame[tcp + 2:tcp + 4])[0] == self.port:
                    payload = frame[tcp + (frame[tcp + 12] >> 4) * 4:14 + struct.unpack('!H', frame[16:18])[0]]
                    if payload[:2] != b'\x16\x03':
                        continue  # the rest of a connection
                    mode = 'tunnel'
            self.seen[mode].setdefault(source, where)

    def compare(self):
        """The problems: an address of one mode in the other, as the source of a frame or inside one."""
        direct, tunneled = self.seen['direct'], self.seen['tunnel']
        problems = [f'{source} is in direct traffic ({direct[source]}) and in tunnel traffic ({tunneled[source]})'
                    for source in sorted(direct.keys() & tunneled.keys())]
        problems += [f'DHCP client ID {client.hex()} is in both' for client in self.clients['direct'] & self.clients['tunnel']]
        # An IP address that the computer had in the other mode, asked for again. Every boot has a new DHCP server that
        # starts with the same addresses: one from an earlier boot counts only if this mode never had it.
        for where, source, wanted, here, ever in self.asked:
            own, other = (direct, tunneled) if source in direct else (tunneled, direct)
            holders = here & other.keys() or (set() if ever & own.keys() else ever & other.keys())
            problems += [f'{where}: {source} asks for {address(wanted)}, which {holder} had' for holder in sorted(holders)]
        only = {'direct': direct.keys() - tunneled.keys(), 'tunnel': tunneled.keys() - direct.keys()}
        # Not the factory address of a simulated radio: 2 and five zeros are in many frames by chance.
        forms = {mode: {form: text for text in addresses if not text.endswith(':00:00:00:00') for form in address_forms(text)}
                 for mode, addresses in only.items()}
        for path, others in self.paths:
            for number, frame in enumerate(frames(path), 1):
                source = mac(frame[6:12])
                for mode, other in (('direct', 'tunnel'), ('tunnel', 'direct')):
                    if source in only[mode]:
                        problems += [f'{path.name} frame {number} from {source} ({mode}) contains {text} ({other})'
                                     for form, text in forms[other].items() if form in frame]
        return problems


def analyze(path, port, secrets, after=0, servers=(SERVER_IP,)):
    """Classify every frame the guest sent after frame number `after`. Returns (stats, unexpected, guest MACs)."""
    stats, unexpected, sources = collections.Counter(), [], set()
    connections, opened = {}, []  # guest port -> its current Connection, and all of them
    for number, frame in enumerate(frames(path), 1):
        stats['total frames'] += 1
        source, ethertype = mac(frame[6:12]), struct.unpack('!H', frame[12:14])[0]
        if source in SLIRP_MACS or source == LAN_MAC:
            stats['received'] += 1
            continue
        if number <= after:
            stats['sent before the rules loaded'] += 1
            continue
        stats['sent by guest'] += 1
        sources.add(source)
        for secret in secrets:
            if secret and secret in frame:
                unexpected.append((number, f'frame contains {secret!r}'))
        if ethertype == 0x0806:
            stats['ARP'] += 1
            unexpected.extend((number, problem) for problem in arp_problems(frame, source))
            continue
        if ethertype != 0x0800:
            unexpected.append((number, f'ethertype {ethertype:#06x}'))
            continue
        ip_header = (frame[14] & 0x0f) * 4
        protocol, sender, destination = frame[23], address(frame[26:30]), '.'.join(map(str, frame[30:34]))
        ports = struct.unpack('!HH', frame[14 + ip_header:14 + ip_header + 4]) if protocol in (6, 17) else None
        if protocol == 17 and ports == (68, 67):
            stats['DHCP'] += 1
            unexpected.extend((number, problem) for problem in dhcp_problems(frame, source))
        elif protocol == 6 and destination in servers and ports[1] == port and sender in POOL:
            stats['TCP to the tunnel server'] += 1
            segment = frame[14 + ip_header:]
            flags, sequence = segment[13], struct.unpack('!I', segment[4:8])[0]
            payload = frame[14 + ip_header + (segment[12] >> 4) * 4:14 + struct.unpack('!H', frame[16:18])[0]]
            if flags & 0x02:
                if ports[0] not in connections or connections[ports[0]].start != sequence + 1:  # not a retransmission
                    connections[ports[0]] = Connection(sequence, number)
                    opened.append((ports[0], connections[ports[0]]))
                    stats['connections to the tunnel server'] += 1
            connection = connections.get(ports[0])
            if connection and flags & 0x10:
                connection.acknowledged = True
            if payload and not (connection and connection.add(sequence, payload)):
                unexpected.append((number, f'TCP to the server on a connection that did not start with a '
                                           f'REALITY ClientHello (port {ports[0]})'))
        else:
            unexpected.append((number, f'IPv4 protocol {protocol} from {sender} to {destination} ports {ports}'))
    for guest_port, connection in opened:
        if connection.verdict is None and connection.acknowledged:
            unexpected.append((connection.number, f'connection to the server without a ClientHello, {len(connection.data)} '
                                                  f'bytes sent (port {guest_port})'))
    return stats, unexpected, sources


def analyze_wifi(path, access_point, stations, secrets):
    """What the access point received from the guest: the handshake, DHCP and ARP only. stations is the
    list of its addresses, one for each time iwd started."""
    stats, unexpected, subnet, current = collections.Counter(), [], ipaddress.IPv4Network('10.77.0.0/24'), 0
    handshakes = set()
    for number, frame in enumerate(frames(path), 1):
        source, ethertype = mac(frame[6:12]), struct.unpack('!H', frame[12:14])[0]
        if source == access_point:
            stats['received'] += 1
            continue
        if frame[:6] == b'\xff' * 6 and frame[12:20] == bytes.fromhex('00060001af810100'):
            # The access point's kernel makes this Layer 2 Update up in the
            # name of a station that joined, to update switches (cfg80211).
            stats['made by the access point'] += 1
            continue
        stats['sent by guest'] += 1
        if source not in stations:
            unexpected.append((number, f'frame from {source}, not a station address'))
        elif source != stations[current]:  # the next start of iwd: the old address is never used again
            if stations.index(source) < current:
                unexpected.append((number, f'frame from the previous address {source}'))
            current = stations.index(source)
        unexpected.extend((number, f'frame contains {secret!r}') for secret in secrets if secret in frame)
        if ethertype == 0x888e:
            stats['EAPOL'] += 1
            handshakes.add(source)
        elif ethertype == 0x0806:
            stats['ARP'] += 1
            unexpected.extend((number, problem) for problem in arp_problems(frame, source, subnet, subnet))
        elif ethertype == 0x0800 and frame[23] == 17 and frame[34:38] == struct.pack('!HH', 68, 67):
            stats['DHCP'] += 1
            unexpected.extend((number, problem) for problem in dhcp_problems(frame, source, subnet))
        else:
            unexpected.append((number, f'ethertype {ethertype:#06x}: {frame[14:60].hex()}'))
    unexpected.extend((0, f'no handshake seen from {station}') for station in stations if station not in handshakes)
    if not stats['DHCP']:
        unexpected.append((0, 'no DHCP seen: the capture did not work'))
    return stats, unexpected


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
    # The same server at an address behind the default gateway.
    remote = remote_address()
    remote_link = work / 'share/link-remote.txt'
    remote_link.write_text(keys['link'].replace(f'@{SERVER_IP}:', f'@{remote}:') + '\n')
    remote_link.chmod(0o600)
    (work / 'share/port').write_text(f'{port}\n')
    (work / 'share/server').write_text(f'{SERVER_IP}\n')
    print(f'remote server: {remote}', flush=True)
    for package in sorted(args.repo.glob('arche-tunnel-[0-9]*.pkg.tar.zst'))[-1:]:
        shutil.copyfile(package, work / 'share' / package.name)

    def run_silent_job(name, script):
        """Run a job while a LAN host keeps asking for the guest's addresses. These frames show that the
        capture records, and nothing may answer them."""
        me, done = bytes.fromhex(LAN_MAC.replace(':', '')), threading.Event()

        def ask():
            while not done.wait(1):
                for target_ip in sorted(POOL):
                    lan.send(ethernet(b'\xff' * 6, me, 0x0806, arp_request(me, LAN_IP, str(target_ip))))

        neighbor = threading.Thread(target=ask)
        neighbor.start()
        try:
            run_job(name, script, 300)
        finally:
            done.set()
            neighbor.join()

    def run_job(name, script, timeout=600):
        job(work, name, PRELUDE + script, timeout)
        return (work / 'share/jobs' / (name + '.sh.log')).read_text()

    target = TLSTarget(work)
    server = Server(work, args.repo, keys, target.port, remote)
    lan = Lan()
    guest = Guest(work, image, lan)
    results, failed = {}, False
    secrets = [b'leaktest', keys['uuid'].encode()]
    # Captures in order; the boots after "runtime-set" each start a new machine.
    silent = ('boot-masked', 'boot-damaged', 'boot-half-off', 'boot-refused')
    try:
        # Boot 1: the installed system, tunneled from power-on.
        guest.start('boot1', 'boot1')
        ready = run_job('boot1-ready', READY, 300)
        machine_id = re.findall(r'^[0-9a-f]{32}$', ready, re.M)[-1]
        secrets += [machine_id.encode(), bytes.fromhex(machine_id)]
        run_job('boot1-checks', CHECKS)
        run_job('boot1-tunnel-down', TUNNEL_DOWN)
        run_job('boot1-network-restarts', NETWORK_RESTARTS)
        run_job('boot1-guard', GUARD)
        setup = run_job('boot1-lan-setup', LAN_SETUP)
        guest_ip = re.search(r'^ADDRESS ([0-9.]+)/', setup, re.M)[1]
        guest_mac = re.search(r'^MAC ([0-9a-f:]+)$', setup, re.M)[1]
        lan_problems = probe_lan(lan, guest_mac, guest_ip)
        for problem in lan_problems:
            print('  UNEXPECTED:', problem)
        failed |= bool(lan_problems)
        run_job('boot1-lan-cleanup', LAN_CLEANUP)
        run_job('boot1-containers', CONTAINERS)
        probe_bridge(lan, re.search(r'^MAC ([0-9a-f:]+)$', run_job('boot1-bridge', BRIDGE_SETUP), re.M)[1])
        run_job('boot1-bridge-cleanup', BRIDGE_CLEANUP)
        run_job('boot1-docker', DOCKER)
        wifi = run_job('boot1-wifi', WIFI)
        run_job('boot1-packages', PACKAGES)
        guest.end_capture('boot1')
        # Off restores direct networking, with another MAC address.
        guest.capture('off')
        run_job('off', TURN_OFF)
        guest.end_capture('off')
        guest.command('set_link', {'name': 'n0', 'up': False})
        run_job('off-no-cable', NO_CABLE)
        guest.command('set_link', {'name': 'n0', 'up': True})
        # Negative control: direct traffic after "off" must be reported as leaks.
        guest.capture('control')
        run_job('control', CONTROL)
        guest.end_capture('control')
        # "set" while the normal network runs, from the factory MAC address.
        run_job('prepare-set', PREPARE_SET)
        guest.capture('runtime-set')
        run_job('runtime-set', RUNTIME_SET)
        run_job('runtime-set-checks', CHECKS)
        run_job('enable-nftables', ENABLE_NFTABLES)
        guest.stop()
        # nftables.service enabled, with a "flush ruleset" configuration.
        guest.start('boot-nftables', 'boot-nftables')
        run_job('boot-nftables-ready', READY, 300)
        run_job('boot-nftables-checks', NFTABLES_BOOT)
        guest.command('set_link', {'name': 'n0', 'up': False})
        run_job('boot-nftables-no-cable', NO_CABLE)
        guest.command('set_link', {'name': 'n0', 'up': True})
        run_job('boot-nftables-cable-back', CABLE_BACK)
        run_job('remove-rules-file', REMOVE_RULES_FILE)
        guest.stop()
        # The rules file is gone: it is regenerated at boot.
        guest.start('boot-regenerated', 'boot-regenerated')
        run_job('boot-regenerated-ready', READY, 300)
        run_job('boot-regenerated-checks', REGENERATED_BOOT)
        guest.end_capture('boot-regenerated')
        guest.capture('set-remote')
        run_job('set-remote', SET_REMOTE)
        guest.end_capture('set-remote')
        guest.stop()
        # A server behind the default gateway.
        (work / 'share/server').write_text(f'{remote}\n')
        guest.start('boot-remote', 'boot-remote')
        run_job('boot-remote-ready', READY, 300)
        run_job('boot-remote-route', REMOTE_ROUTE)
        run_job('boot-remote-checks', CHECKS)
        run_job('mask-kill-switch', MASK_KILL_SWITCH)
        guest.stop()
        # The kill switch unit is masked: the network never comes up.
        guest.start('boot-masked', 'boot-masked')
        run_silent_job('boot-masked-no-network', NO_NETWORK)
        run_job('damage-config', DAMAGE_CONFIG)
        guest.stop()
        # The configuration is damaged: everything is blocked and the network never comes up.
        guest.start('boot-damaged', 'boot-damaged')
        run_silent_job('boot-damaged-no-network', DAMAGED_BOOT)
        guest.end_capture('boot-damaged')
        guest.capture('half-off')
        run_job('half-off', HALF_OFF)
        guest.stop()
        # "off" was interrupted: still no network, and running it again finishes.
        guest.start('boot-half-off', 'boot-half-off')
        run_silent_job('boot-half-off-no-network', NO_NETWORK)
        guest.end_capture('boot-half-off')
        run_job('finish-off', FINISH_OFF)
        run_job('load', LOAD, 1200)
        wifi_off = run_job('wifi-off', WIFI_OFF)
        guest.stop()
        # The addresses of the card, over every way to turn the tunnel on and off.
        guest.start('addresses', 'addresses')
        run_job('addresses', ADDRESSES, 1200)
        guest.stop()
        guest.start('identifiers', 'identifiers')
        run_job('identifiers', IDENTIFIERS, 1200)
        time.sleep(45)  # it suspends and resumes
        guest.stop()
        guest.start('boot-link', 'boot-link')
        run_job('boot-link-ready', READY, 300)
        run_job('boot-link', EARLY_LINK)
        guest.stop()
        # The card keeps its factory address: not one frame.
        guest.start('boot-refused', 'boot-refused')
        run_silent_job('boot-refused-no-network', REFUSED)
        guest.end_capture('boot-refused')
        run_job('boot-refused-accepted', ACCEPTED)
        guest.stop()
    finally:
        if guest.process and guest.process.poll() is None:
            guest.command('quit')
        server.stop()
        target.server.shutdown()

    stations = re.findall(r'^STATION ([0-9a-f:]+)$', wifi, re.M)
    stats, unexpected = analyze_wifi(work / 'share/wifi.pcap', re.search(r'^AP ([0-9a-f:]+)$', wifi, re.M)[1], stations, secrets)
    stats['unexpected'] = len(unexpected)
    results['wifi'] = dict(stats, guest_macs=stations)
    print('wifi: ' + ', '.join(f'{key} {value}' for key, value in stats.items()), flush=True)
    for number, problem in unexpected[:20]:
        print(f'  UNEXPECTED frame {number}: {problem}')
    print(f'  guest MAC addresses: {", ".join(stations)}')
    if unexpected or any(station.startswith('02:00:00:00') for station in stations):  # the simulated radio's factory address
        failed = True
    if len(stations) != 2 or len(set(stations)) != 2:
        failed = True
        print('UNEXPECTED: the Wi-Fi address did not change when iwd started again')

    session = re.findall(r'^STATION ([0-9a-f:]+)$', wifi_off, re.M)[0]
    boot1_mac = re.search(r'^([0-9a-f]{2}(:[0-9a-f]{2}){5})$', ready, re.M)[1]
    for name, path, address_before in (('off', work / 'off.pcap', boot1_mac), ('wifi-off', work / 'share/wifi-off.pcap', session)):
        problems = after_off(path, address_before)
        results[name] = {'session': address_before, 'unexpected': len(problems)}
        print(f'{name}: the session had {address_before}, unexpected {len(problems)}')
        for number, problem in problems[:20]:
            failed = True
            print(f'  UNEXPECTED frame {number}: {problem}')

    use = AddressUse(port, (SERVER_IP, remote))
    for path in sorted(work.glob('all-*.pcap'), key=lambda path: path.stat().st_mtime):
        use.add(path)
    for job_log, path in ((wifi, work / 'share/wifi.pcap'), (wifi_off, work / 'share/wifi-off.pcap')):
        use.add(path, ipaddress.IPv4Network('10.77.0.0/24'), re.findall(r'^AP ([0-9a-f:]+)$', job_log, re.M))
    problems = use.compare()
    results['addresses'] = {**{mode: seen for mode, seen in use.seen.items()}, 'problems': problems}
    print(f'all captures: {len(use.seen["direct"])} addresses in direct traffic, {len(use.seen["tunnel"])} in tunnel traffic, '
          f'{len(use.seen["direct"].keys() & use.seen["tunnel"].keys())} in both, {len(problems)} problems')
    for problem in problems[:20]:
        print('  UNEXPECTED:', problem)
    # Nor may a tunnel address send anything of direct traffic, such as the host name, before it is used with the tunnel.
    own = (FACTORY_MAC, '02:aa:bb:cc:dd:', '02:00:00:00:')  # the card, the addresses that the jobs set, the simulated radios
    unknown = {source: where for source, where in use.seen['direct'].items() if not source.startswith(own)}
    if unknown:
        problems.append(unknown)
        print(f'  UNEXPECTED: direct traffic from addresses that neither the card nor the user has: {unknown}')
    # What the guest itself said it used: the captures must have all of them, on the right side.
    logs = ''.join((work / f'share/jobs/{name}.sh.log').read_text() for name in ('addresses', 'identifiers', 'boot-link', 'boot-refused-accepted'))
    for word, mode in (('DIRECT', 'direct'), ('TUNNELED', 'tunnel')):
        missing = set(re.findall(rf'^{word} ([0-9a-f:]+)$', logs, re.M)) - use.seen[mode].keys()
        if missing:
            problems.append(missing)
            print(f'  UNEXPECTED: not found in {mode} traffic: {missing}')
    failed |= bool(problems)

    boot_macs = []
    # "set-remote" moves from one server address to the other; the captures after it have the second.
    servers = {'set-remote': (SERVER_IP, remote), 'boot-remote': (remote,), 'half-off': (remote,)}
    for capture in ('boot1', 'runtime-set', 'boot-nftables', 'boot-regenerated', 'set-remote', 'boot-remote', 'half-off', *silent):
        after = rules_loaded_at(work / 'runtime-set.pcap') if capture == 'runtime-set' else 0
        stats, unexpected, sources = analyze(work / (capture + '.pcap'), port, secrets, after, servers.get(capture, (SERVER_IP,)))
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
        if capture in silent and stats['sent by guest']:
            failed = True
            print(f'  UNEXPECTED: the guest sent frames with a broken kill switch')
        if not stats['received']:
            failed = True
            print('  UNEXPECTED: nothing was received, so the capture did not record')
        if capture.startswith('boot') and capture not in silent:
            if len(sources) != 1:
                failed = True
                print(f'  UNEXPECTED: {len(sources)} MAC addresses in one boot')
            boot_macs.append(sources)
    if any(earlier & later for index, earlier in enumerate(boot_macs) for later in boot_macs[index + 1:]):
        failed = True
        print('UNEXPECTED: the MAC address did not change between boots')
    # One constant mark would be known to every container.
    marks = [re.search(r'^MARK (.+)$', (work / f'share/jobs/{boot}-ready.sh.log').read_text(), re.M)[1]
             for boot in ('boot1', 'boot-nftables', 'boot-regenerated', 'boot-remote')]
    if len(set(marks)) != len(marks):
        failed = True
        print(f'UNEXPECTED: the mark did not change between boots: {marks}')
    control, leaks, _ = analyze(work / 'control.pcap', port, secrets)
    print(f'control (tunnel off): {control["sent by guest"]} frames sent, {len(leaks)} reported as leaks')
    reported = '\n'.join(problem for _, problem in leaks)
    for problem in ('ethertype 0x888e', 'ethertype 0x88b6', 'DHCP option 12', 'without a ClientHello',
                    "contains b'leaktest'", 'IPv4 protocol 6', 'IPv4 protocol 17'):
        if problem not in reported:
            failed = True
            print(f'UNEXPECTED: the analyzer did not notice direct traffic: {problem}')
    tunnel_traffic = (work / 'server.log').read_text()
    for destination in ('1.1.1.1:853', '9.9.9.9:853'):
        print(f'server forwarded {destination}: {tunnel_traffic.count(destination)} connections')
    if '853' not in tunnel_traffic or 'accepted' not in tunnel_traffic:
        failed = True
        print('UNEXPECTED: the server saw no DNS over TLS through the tunnel')
    if VIA_GUEST in tunnel_traffic:
        failed = True
        print('UNEXPECTED: a host on the local network routed traffic into the tunnel')
    if VIA_BRIDGE in tunnel_traffic:
        failed = True
        print('UNEXPECTED: a host on the local network routed traffic into the tunnel through a bridge')
    results['lan_probe_problems'] = lan_problems
    (work / 'results.json').write_text(json.dumps(results, indent=2))
    print('FAILED' if failed else 'PASSED: no frame left the guest outside the tunnel')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
