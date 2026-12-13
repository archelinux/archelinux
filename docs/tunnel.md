# Tunnel

[Back to archelinux](../README.md)

The optional tunnel sends TCP and UDP traffic from this computer, its containers and its virtual machines through one Xray server that you control or trust. A kill switch, loaded before any network interface comes up, blocks everything else. If the tunnel is down, nothing gets through. The local network sees only DHCP, ARP and encrypted traffic to the server. On Wi-Fi it also sees the frames that find and join the network (association and authentication).

Two things work differently from a normal connection. HTTP/3 (QUIC, UDP port 443) is blocked, and browsers use HTTP/2 instead. Pings never leave the computer: Xray answers them itself, for any address, so a successful ping says nothing about the connection. Only pings to the server's own address get no answer. Use `arche-tunnel test`.

## Turn it on

You need a `vless://` share link for a VLESS server with REALITY over TCP and `flow=xtls-rprx-vision`, whose address is an IPv4 address. Other link types are refused. That includes links that name the server by a domain name, because looking up the name would send it to the local network's DNS in clear text.

**While installing:** open **Tunnel** in the installer and enter the link. The live system switches to the tunnel immediately and stays on it until it shuts down, so the installation downloads go through the server. The installed system then uses the tunnel from its first boot.

Until you enter the link, the live system uses the network directly. The local network and the internet provider can see:

- the network card's factory MAC address and the host name `archelinux`, in DHCP requests and local name announcements (LLMNR)
- on networks with IPv6, an address that contains the factory MAC address. Every server that the live system contacts over IPv6 sees it too
- name lookups for `geo.mirror.pkgbuild.com` and `0.arch.pool.ntp.org`, downloads of the package lists from an Arch mirror, a clock sync and a ping to 1.1.1.1

So they can tell that an Arch-based system is being installed on this computer, and when. From the Tunnel step on, the network card has a random MAC address and the mirror traffic goes through the server. The network can still connect the two, because the new address appears on the same cable or access point.

To reveal none of this, turn the tunnel on before the first connection:

1. Start the live system with the network cable unplugged. The installer needs a connection, so it closes and leaves you at a command prompt. If it offers to join Wi-Fi, choose **No**.
2. Run `arche-tunnel set` and enter the link. The console has no clipboard, so you can also keep the link in a file on a USB drive: `mount --mkdir /dev/sdX1 /run/usb`, then `arche-tunnel set /run/usb/link.txt`.
3. Plug the cable in, or join Wi-Fi with `iwctl station wlan0 connect "NETWORK NAME"`.
4. Run `arche-tunnel test --wait 60`. When it says that it is connected, run `arche-install`. The installer shows the tunnel as on and gives the new system the same one.

Only the installer's menu sets up a tunnel. A saved configuration never contains it, because the link is secret. To install with `--config` and `--silent`, turn the tunnel on in the live system first; the new system then gets it too. `arche-install --unattended` and the `minimal` and `only_hd` scripts install systems without a tunnel, so they refuse to run while the live system has one.

**On an installed system:** install `arche-tunnel`, then pass the link on standard input or in a file. Never pass the link as an argument, because other users can see it in the process list and it stays in your shell history.

```sh
sudo pacman -Syu arche-tunnel
sudo arche-tunnel set          # paste the link at the hidden prompt
sudo arche-tunnel set link.txt # or read it from a file
```

`sudo arche-tunnel status` shows whether the kill switch is active, whether Xray is running and which server is used. It sends nothing, so it can't tell whether the server answers. `arche-tunnel test` checks that names resolve and connections work. `sudo arche-tunnel off` deletes the server configuration and the kill switch, and restores normal networking.

Before anything goes out directly, `off` closes all connections and gives every network interface its factory MAC address again, so the network does not see the address used with the tunnel together with the host name. It can still tell that one device left and another one joined at the same moment, on the same switch port or with the same signal strength. If that matters, shut down, and start without the tunnel later or on another network. Some network hardware refuses to change its address while the system runs. `off` then removes the tunnel but leaves the whole network off until you restart the computer. If `off` is interrupted, everything stays blocked, also after a restart, until you run it again. If it says "Tunnel off, but ... did not start" and exits with status 1, the tunnel is off and traffic goes out directly as soon as the network works: run `off` again or restart the computer.

## What changes while it is on

- An nftables kill switch drops all IPv4 and IPv6 traffic that does not use the tunnel. Only loopback, the tunnel, Xray's own connection to the pinned server address and port, the DHCPv4 client and ARP for this computer's own address can pass. A second filter on the way out of every network interface, including ones added later, drops every frame that the first one did not let through, so packet sockets can't get around it.
- Containers and virtual machines that use a bridge or veth pair (Docker, Podman and libvirt's default network) reach the internet only through the tunnel. They and this computer can't connect to each other; the next two points say what that means. The rule covers a bridge with the physical interface in it, and other computers on the local network can't use such a bridge to get into the tunnel. Interfaces that share the physical interface directly, such as macvlan, ipvlan and macvtap, get no connection, because the second filter drops their frames. A device passed through to a virtual machine (PCI passthrough) is outside this computer's control and is not covered.
- Docker works with the default network and with networks that you create: containers reach the internet, resolve names and connect to each other, also by container name on your own networks. Opening a container's address from this computer fails, and published ports don't work on `localhost` or from the local network. They answer only programs on this computer that use its own address on the local network, for example `curl http://192.168.1.20:8080`. `docker exec` works. With Podman run as root, containers on the default network reach the internet and resolve names. On networks made with `podman network create`, names don't resolve, because the DNS server for them runs on this computer. Create them with `--disable-dns`; containers then can't find each other by name.
- Virtual machines on libvirt's default network get no address and no DNS, because libvirt's DHCP and DNS server runs on this computer. Set them by hand in the virtual machine: an unused address such as `192.168.122.10/24`, the gateway `192.168.122.1` and the DNS server `1.1.1.1`. SSH from this computer to the virtual machine doesn't work; use the console.
- Docker and containerd run with limits that their containers inherit. Containers can't open AF_XDP sockets, which would send frames below the kill switch, and can't use io_uring or 32-bit system calls, which are ways around that limit. 32-bit programs don't run in these containers. Turning the tunnel on restarts both services if they are running. That stops Docker's containers, and only those with a restart policy start again. After an update of `arche-tunnel`, restart Docker and containerd (`systemctl restart docker containerd`) or the computer, so that new limits apply. The network services that are running also keep their old settings after an update, until the computer restarts. After `arche-tunnel off`, the limits last until the services restart.
- The local network can't reach this computer or route through it. It doesn't answer pings, and it answers ARP only for its own address on the local network.
- If the configuration is damaged at boot, the kill switch loads rules that block everything, and the network services do not start. If no rules can be loaded at all, for example because `nft` fails or the `arche-kill-switch` unit is masked, there is no filter. What protects you then is that systemd-networkd, iwd, systemd-resolved and systemd-timesyncd refuse to start, so nothing brings the network up. That does not stop a program run as root that sets up the network by itself. Rules are rebuilt from the configuration at every boot and after package upgrades. Removing `arche-tunnel` or `xray` is refused while the tunnel is on. Run `arche-tunnel off` first.
- The local network is blocked too, so printers and file shares on the LAN are out of reach. Captive portals (hotel or airport Wi-Fi login pages) can't open.
- IPv6 is off on every interface except loopback.
- DNS uses DNS over TLS to Cloudflare (1.1.1.1) and Quad9 (9.9.9.9) through the tunnel. DNS servers from DHCP are ignored, and LLMNR and multicast DNS are off.
- DHCP uses the RFC 7844 anonymity profile. It does not send the host name or an ID derived from the machine ID.
- Ethernet gets a new random MAC address at every boot, every time `arche-tunnel set` runs and when you plug a network card in, also if you chose an address yourself. No address that a card had without the tunnel is used with it, or the other way around. A card that does not accept a new address stays off while the tunnel is on, and `arche-tunnel set` and `arche-tunnel status` name it. iwd gives Wi-Fi a new, fully random MAC address each time it starts, which is normally once per boot. Within one boot, every Wi-Fi network you join sees the same address.
- The clock syncs with time.cloudflare.com by IP address, through the tunnel.
- Network files in `/etc/systemd/network` are overridden, so wired and wireless interfaces always use DHCP. A `.network` file whose name sorts before `00-arche-tunnel` would come first, so `arche-tunnel set` refuses to turn the tunnel on until you rename it. If one appears later, everything is blocked at the next boot. `/etc/iwd/main.conf` is not read. Static addressing is not supported in tunnel mode, also if you chose manual addresses in the installer.
- systemd-networkd and iwd run the network on every desktop. NetworkManager, which KDE Plasma, Cinnamon, COSMIC and Deepin bring along, does not start while the tunnel is on, and neither do dhcpcd, dhclient, connman, netctl, ifplugd, PPP connections, iwd's `ead` or wpa_supplicant. Wired networks that need a login (802.1X) therefore don't work. The network menus of these desktops and of GNOME don't work. Join Wi-Fi with `iwctl` in a terminal. Location services in GNOME, COSMIC and Budgie can send the names of nearby Wi-Fi networks to a location provider through the tunnel, which reveals where you are. Turn them off in the desktop's settings.
- Xray runs as the `xray` user with no capabilities and logs nothing. The tunnel interface `xray0` is created for it by systemd-networkd.
- The installer doesn't turn Bluetooth on when a tunnel is set. The server settings are stored in `/etc/xray/arche.json`, which only `root` and the `xray` group can read.

## What it can't hide

- **That you use a proxy.** The network sees encrypted TCP traffic to one address, with traffic volume and timing. REALITY makes this traffic look like a TLS connection to the cover site, but whoever controls or watches the server sees all your destinations.
- **The firmware.** Before Linux starts, the UEFI firmware can use the network cable itself, for example to look for a network boot server. That shows the factory MAC address, and the tunnel can't prevent it. Turn off network boot (PXE, HTTP boot) and the network stack in the firmware settings, also before you start the live system.
- **Your hardware.** The first association with a Wi-Fi network reveals a random MAC address and the device's Wi-Fi capabilities. iwd also probes for saved hidden networks by name, so don't save hidden networks. Bluetooth, if it's on, advertises the device name to anyone nearby. Remote management built into some computers, such as Intel AMT (vPro), uses the network interface independently of the operating system. Turn it off in the firmware settings.
- **Browser fingerprints.** WebRTC can show websites this computer's local addresses, including its address on the local network. Browsers also reveal fonts, screen size and time zone. Use a hardened browser profile if that matters.
- **What happened before the tunnel was turned on.** In the live system, everything before the Tunnel step goes out directly, as described above.
- **The time.** A badly wrong clock can stop DNS over TLS until the time syncs through the tunnel.
- **Root.** Programs running as root can remove the kill switch or work around it. `arche-tunnel status` warns about other running network managers. `nftables.service` loads `/etc/nftables.conf` and the kill switch together, so a `flush ruleset` line there is safe, but running `nft -f /etc/nftables.conf` by hand removes the kill switch until you run `arche-tunnel set` again or restart the computer.
- **Containers on the host's network.** A container with `--network host` shares this computer's network stack. Root in it can act as the users that the kill switch lets through. It can then send its own DHCP requests, Wi-Fi authentication frames and connections to the server. With `--privileged` or `CAP_NET_ADMIN` it can remove the kill switch. The limits described above cover only containers that the Docker and containerd services start. Any other container on the host's network that has `CAP_NET_RAW` can send whatever it wants through an AF_XDP socket. Examples are Podman run as root with `--network host --cap-add NET_RAW`, and `systemd-nspawn` without a private network. Don't run containers that you don't trust this way. `arche-tunnel status` warns when Docker or containerd runs without the limits.
- **Disk contents.** The installed packages, the server address in `/etc/xray/arche.json` and the systemd journal entries for the tunnel service reveal that the tunnel is used. `arche-tunnel off` deletes the configuration, but SSDs, journaling file systems and Btrfs snapshots can keep old copies. A snapshot from before the tunnel was turned on starts without it. Full-disk encryption protects them when the computer is off.
