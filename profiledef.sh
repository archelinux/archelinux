#!/usr/bin/env bash
# shellcheck disable=SC2034

iso_name="archelinux"
iso_label="ARCHE_$(date --date="@${SOURCE_DATE_EPOCH:-$(date +%s)}" +%Y%m)"
iso_publisher="Arche Linux <https://archelinux.github.io/>"
iso_application="Arche Linux"
iso_version="$(date --date="@${SOURCE_DATE_EPOCH:-$(date +%s)}" +%Y.%m.%d)"
install_dir="arch"
buildmodes=('iso')
bootmodes=('bios.syslinux.mbr' 'bios.syslinux.eltorito'
           'uefi-ia32.grub.esp' 'uefi-x64.grub.esp'
           'uefi-ia32.grub.eltorito' 'uefi-x64.grub.eltorito')
arch="x86_64"
pacman_conf="pacman.conf"
airootfs_image_type="erofs"
# No ztailpacking: erofs-utils 1.9.4 corrupts some files with it and LZMA.
airootfs_image_tool_options=('-zlzma,109')
bootstrap_tarball_compression=(zstd -c -T0 --long -19)
file_permissions=(
  ["/etc/shadow"]="0:0:400"
  ["/root/arche-install"]="0:0:755"
)
