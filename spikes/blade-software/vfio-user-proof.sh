#!/usr/bin/env bash
# The smallest proof of a QEMU host with a device served by another process:
# an x86-64 guest finds libvfio-user's sample GPIO card, served over a UNIX
# socket, on its own PCI bus. No driver binds: the guest only lists it.
#
#   spikes/blade-software/vfio-user-proof.sh OUT
#
# All of it in an Ubuntu 26.04 container (QEMU 10.2, whose client has
# vfio-user-pci), with QEMU's translation and no KVM, and no root here.
set -euo pipefail
out=$(realpath -m "${1:?OUT}")/vfio-user
mkdir -p "$out"
docker run --rm --platform linux/amd64 -v "$out:/out" ubuntu:26.04 bash -euc '
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -qq -y --no-install-recommends qemu-system-x86 \
    busybox-static linux-image-virtual build-essential meson ninja-build \
    pkg-config libjson-c-dev libcmocka-dev git ca-certificates cpio \
    >/dev/null
  qemu-system-x86_64 --version | head -1
  git -c advice.detachedHead=false clone -q --depth 1 --branch v0.8 \
    https://github.com/nutanix/libvfio-user /src
  meson setup /src/build /src | tail -3 && ninja -C /src/build samples/gpio-pci-idio-16 | tail -2

  # A guest of busybox: list the PCI bus from sysfs (the busybox Ubuntu ships has
  # no lspci), then switch off.
  mkdir -p /init.d/bin /init.d/proc /init.d/sys /init.d/dev
  cp /bin/busybox /init.d/bin/
  cat >/init.d/init <<EOF
#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc proc /proc; mount -t sysfs sys /sys
echo "@@ the guest sees:"
for d in /sys/bus/pci/devices/*; do
  echo "\$d \$(cat \$d/vendor):\$(cat \$d/device) driver=\$(basename \$(readlink \$d/driver) 2>/dev/null)"
done
poweroff -f
EOF
  chmod +x /init.d/init
  (cd /init.d && find . | cpio -o -H newc 2>/dev/null) >/out/initramfs.cpio

  rm -f /tmp/vfio-user.sock
  /src/build/samples/gpio-pci-idio-16 -v /tmp/vfio-user.sock >/out/server.log 2>&1 &
  sleep 1
  time timeout 600 qemu-system-x86_64 -nographic -display none -m 512 \
    -net none -no-reboot \
    -kernel /boot/vmlinuz-* -initrd /out/initramfs.cpio \
    -append "console=ttyS0 quiet panic=-1" \
    -device "{\"driver\":\"vfio-user-pci\",\"socket\":{\"path\":\"/tmp/vfio-user.sock\",\"type\":\"unix\"}}" \
    >/out/guest.log 2>&1 || true
  grep -A20 "@@ the guest sees" /out/guest.log
  echo "@@ the server says:"; head -20 /out/server.log
'
