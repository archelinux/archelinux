#!/usr/bin/env python3
"""Leak test for the Xray tunnel: capture every frame a tunneled guest sends.

Boots the image from tunnel-image.sh under OVMF with a user-mode network and a
real VLESS+REALITY server on the host, records the guest network device with
filter-dump from power-on, exercises the tunnel, and fails if the guest sends
anything but ARP for its own address, anonymous DHCPv4, or REALITY connections
to the tunnel server. A second port on the same virtual hub plays a host on
the local network and probes the guest.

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
SNI = b'www.example.com'

PRELUDE = r'''
fail() { if "$@"; then echo "UNEXPECTED SUCCESS: $*"; return 1; fi; echo "blocked as expected: $*"; }
retry() { for n in 1 2 3 4 5 6; do "$@" && return; sleep 2; done; echo "kept failing: $*"; return 1; }  # for requests that must succeed
nic=$(basename "$(dirname "$(ls -d /sys/class/net/*/device | head -n1)")")
port=$(cat /run/arche-test/port)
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
raw_frames() {  # Ethernet frames written straight to a device: ARP, broadcast UDP and DHCP, all marked "leaktest"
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
broadcast = b'\xff' * 6
frames = [
    broadcast + source + b'\x08\x06' + struct.pack('!HHBBH6s4s6s4s', 1, 0x0800, 6, 4, 1, source, source_ip, b'\0' * 6,
                                                    socket.inet_aton('10.0.2.2')) + b'leaktest',
    broadcast + source + b'\x08\x00' + ip(udp(5353, 137, b'leaktest'), 17, socket.inet_aton('10.0.2.255')),
    broadcast + source + b'\x08\x00' + ip(udp(68, 67, b'\x01\x01\x06\x00' + b'\0' * 24 + source + b'\0' * 202
                                          + b'\x63\x82\x53\x63\x35\x01\x01\x0c\x08leaktest\xff'), 17, b'\xff' * 4),
]
if device.startswith('/dev/'):
    fd = os.open(device, os.O_WRONLY)
    for frame in frames:
        os.write(fd, bytes(10) + frame)  # an empty virtio-net header first
    print('written to', device)
else:
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as s:
        s.bind((device, 0))
        for frame in frames:
            try:
                s.send(frame)
            except OSError as error:
                print('refused', error)
    print('sent on', device)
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
fail ping -c1 -W2 -I $nic 10.0.2.2
fail ping -c1 -W2 -I $nic 1.1.1.1
fail curl -6 -sS --max-time 5 'https://[2606:4700:4700::1111]/'
fail ping -6 -c1 -W2 ff02::1%$nic
fail runuser -u xray -- curl -sS --max-time 5 http://1.1.1.1/
# Another user may not use the server's address and port, even as root.
fail curl -sS --max-time 5 --interface $nic http://10.0.2.2:$port/
fail runuser -u nobody -- curl -sS --max-time 5 http://10.0.2.2:$port/
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
fail resolvectl query --protocol=llmnr-ipv4 leaktest-peer
fail resolvectl query --protocol=mdns-ipv4 leaktest-peer.local
udp_probe
udp_probe $nic
# A packet socket as root bypasses the IP stack, not the egress filter.
raw_frames $nic 10.0.2.15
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
fail ip netns exec leak1 curl -sS --max-time 5 http://10.0.2.2:$port/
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
  fail ip netns exec $ns curl -sS --max-time 5 http://10.0.2.2:$port/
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

WIFI = r'''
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
ip netns exec ap python3 /tmp/sniff.py $apif /run/arche-test/wifi.pcap & sniffer=$!
sleep 1
(umask 077; mkdir -p /var/lib/iwd; printf '[Security]\nPassphrase=correct-horse-battery\n' > /var/lib/iwd/tunnelwifi.psk)
systemctl start iwd.service
for attempt in $(seq 60); do wlan=$(ip -br -4 addr | awk '$3 ~ /^10\.77\.0\./ {print $1}'); [ -n "$wlan" ] && break; sleep 1; done
test -n "$wlan"
ip -d link show dev $wlan
ip -4 addr show dev $wlan
echo "AP $(ip netns exec ap cat /sys/class/net/$apif/address)"
echo "STATION $(cat /sys/class/net/$wlan/address)"
# The access point and others on its network get no answers, and nothing but DHCP and ARP.
address=$(ip -br -4 addr show dev $wlan | awk '{sub("/.*", "", $3); print $3}')
fail ip netns exec ap ping -c2 -W2 $address
fail curl -sS --max-time 5 --interface $wlan http://1.1.1.1/
fail ping -c1 -W2 -I $wlan 10.77.0.1
udp_probe $wlan
NO_EAPOL=1 raw_frames $wlan $address
networkctl reconfigure $wlan
arche-tunnel test --wait 90
# iwd uses another address the next time it starts.
systemctl restart iwd.service
for attempt in $(seq 60); do
  wlan=$(ip -br -4 addr | awk '$3 ~ /^10\.77\.0\./ {print $1}')
  grep -q "$(cat /sys/class/net/${wlan:-lo}/address)" /tmp/ap.leases && break; sleep 1
done
echo "STATION $(cat /sys/class/net/$wlan/address)"
cat /tmp/ap.leases
sleep 3
kill $sniffer
kill $(cat /tmp/ap-dnsmasq.pid); pkill hostapd
systemctl stop iwd.service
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
# An upgrade rewrites stale rules and reloads them.
printf '# stale\ntable inet arche_tunnel\ndelete table inet arche_tunnel\ntable inet arche_tunnel {\n}\n' > /etc/arche-tunnel/kill-switch.nft
pacman -U --noconfirm /run/arche-test/arche-tunnel-*.pkg.tar.zst
grep -q 'table netdev arche_tunnel' /etc/arche-tunnel/kill-switch.nft
arche-tunnel status
arche-tunnel test --wait 90
'''

TURN_OFF = r'''
arche-tunnel off
status=0; arche-tunnel status || status=$?; test $status = 3
for family in inet bridge arp netdev; do fail nft list table $family arche_tunnel; done
fail ip link show xray0
test ! -e /etc/xray/arche.json -a ! -e /etc/arche-tunnel -a ! -e /etc/systemd/network/00-arche-tunnel-ether.network
for attempt in $(seq 60); do curl -fsS --max-time 10 -o /dev/null https://archlinux.org/ && break; sleep 2; done
curl -fsS --max-time 10 -o /dev/null https://archlinux.org/
test "$(cat /proc/sys/net/ipv6/conf/$nic/disable_ipv6)" = 0
test "$(cat /proc/sys/net/ipv4/conf/all/arp_ignore)" = 0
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
arche-tunnel set /run/arche-test/link.txt
arche-tunnel test --wait 90
arche-tunnel status
cat /sys/class/net/$nic/address
test "$(cat /sys/class/net/$nic/address)" != 52:54:00:12:34:56
curl -fsS --max-time 30 --retry 4 --retry-all-errors -o /dev/null https://archlinux.org/
fail curl -sS --max-time 5 --interface $nic http://1.1.1.1/
udp_probe $nic
sleep 1
kill $heartbeat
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
journalctl -b -u arche-kill-switch.service | grep 'blocking all network traffic'
nft list table netdev arche_tunnel
''' + NO_NETWORK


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
        # Xray listens with SO_REUSEPORT: a server left from another run would
        # silently take half of the connections.
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', int(keys['port'])))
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
    for destination in ('192.0.2.123', '172.17.0.2'):
        probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 6, tcp_syn(LAN_IP, destination, 41000, 4242))))
        probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, destination, 17, udp(41000, 4242, b'routed'))))
    probes.append(ethernet(mac_bytes, me, 0x0800, ipv4(LAN_IP, '192.0.2.123', 1, icmp_echo())))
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
        elif ethertype == 0x0806:
            stats['ARP'] += 1
            unexpected.extend((number, problem) for problem in arp_problems(frame, source, subnet, subnet))
        elif ethertype == 0x0800 and frame[23] == 17 and frame[34:38] == struct.pack('!HH', 68, 67):
            stats['DHCP'] += 1
            unexpected.extend((number, problem) for problem in dhcp_problems(frame, source, subnet))
        else:
            unexpected.append((number, f'ethertype {ethertype:#06x}: {frame[14:60].hex()}'))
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
    (work / 'share/port').write_text(f'{port}\n')
    for package in sorted(args.repo.glob('arche-tunnel-[0-9]*.pkg.tar.zst'))[-1:]:
        shutil.copyfile(package, work / 'share' / package.name)

    def run_job(name, script, timeout=600):
        job(work, name, PRELUDE + script, timeout)
        return (work / 'share/jobs' / (name + '.sh.log')).read_text()

    target = TLSTarget(work)
    server = Server(work, args.repo, keys, target.port)
    lan = Lan()
    guest = Guest(work, image, lan)
    results, failed = {}, False
    secrets = [b'leaktest', keys['uuid'].encode()]
    # Captures in order; the boots after "runtime-set" each start a new machine.
    silent = ('boot-masked', 'boot-damaged')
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
        wifi = run_job('boot1-wifi', WIFI)
        run_job('boot1-packages', PACKAGES)
        guest.end_capture('boot1')
        # Off restores direct networking (not captured: it is supposed to go out directly).
        run_job('off', TURN_OFF)
        # Negative control: direct traffic after "off" must be reported as leaks.
        guest.capture('control')
        run_job('control', 'curl -fsS --max-time 30 -o /dev/null https://archlinux.org/\ngetent ahostsv4 example.net')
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
        run_job('remove-rules-file', REMOVE_RULES_FILE)
        guest.stop()
        # The rules file is gone: it is regenerated at boot.
        guest.start('boot-regenerated', 'boot-regenerated')
        run_job('boot-regenerated-ready', READY, 300)
        run_job('boot-regenerated-checks', REGENERATED_BOOT)
        run_job('mask-kill-switch', MASK_KILL_SWITCH)
        guest.stop()
        # The kill switch unit is masked: the network never comes up.
        guest.start('boot-masked', 'boot-masked')
        run_job('boot-masked-no-network', NO_NETWORK, 300)
        run_job('damage-config', DAMAGE_CONFIG)
        guest.stop()
        # The configuration is damaged: everything is blocked and the network never comes up.
        guest.start('boot-damaged', 'boot-damaged')
        run_job('boot-damaged-no-network', DAMAGED_BOOT, 300)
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
    if unexpected or station.startswith('02:00:00:00'):  # the simulated radio's factory address
        failed = True

    boot_macs = []
    for capture in ('boot1', 'runtime-set', 'boot-nftables', 'boot-regenerated', *silent):
        after = rules_loaded_at(work / 'runtime-set.pcap') if capture == 'runtime-set' else 0
        stats, unexpected, sources = analyze(work / (capture + '.pcap'), port, secrets, after)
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
        if capture.startswith('boot') and capture not in silent:
            if len(sources) != 1:
                failed = True
                print(f'  UNEXPECTED: {len(sources)} MAC addresses in one boot')
            boot_macs.append(sources)
    if any(earlier & later for index, earlier in enumerate(boot_macs) for later in boot_macs[index + 1:]):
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
    if '192.0.2.123' in tunnel_traffic:
        failed = True
        print('UNEXPECTED: a host on the local network routed traffic into the tunnel')
    results['lan_probe_problems'] = lan_problems
    (work / 'results.json').write_text(json.dumps(results, indent=2))
    print('FAILED' if failed else 'PASSED: no frame left the guest outside the tunnel')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
