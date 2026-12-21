#!/bin/bash
set -euo pipefail

chmod 755 "$HOME"
arch=${1:?expected amd64 or arm64}
case "$arch" in amd64|arm64) ;; *) exit 2 ;; esac

# Run the namespace helpers natively, even for a foreign guest. grml-live
# normally infers the target from the builder's dpkg architecture.
if [ "$arch" != "$(dpkg --print-architecture)" ]; then
    lib=source/usr/lib/grml-live/grml_live
    sed -i "s/arch = dpkg_architecture(builder_programs)/arch = '$arch'/" "$lib/main.py"
    sed -i "/^ *\"mmdebstrap\",$/a\        '--architectures=$arch', '--skip=check/qemu'," "$lib/minifai.py"
    grep -q -- "--architectures=$arch" "$lib/minifai.py"
    grep -q "arch = '$arch'" "$lib/main.py"
fi
config=$PWD/source/config

# Keep grml-live's build-time initramfs, GRUB and EFI machinery. Install
# Debian's live-boot and our own package selection and runtime configuration.
cd "$config"
rm -f scripts/RELEASE/*
rm -f package_config/{GRMLBASE,DEBIAN_TRIXIE}
cp /recipe/packages package_config/RESCUE
rm -f files/GRMLBASE/etc/apt/sources.list.d/grml.sources
sed -i '/Check-Valid-Until/d' files/GRMLBASE/etc/apt/apt.conf.d/15grml-live
sed -i 's/deb deb-src/deb/g' files/DEBIAN_TRIXIE/etc/apt/sources.list.d/debian.sources
find scripts/GRMLBASE -type f ! -name 80-initramfs -delete
find media-scripts/GRMLBASE -type f ! -name 01-linux ! -name 20-bootid \
    ! -name 31-grub ! -name 39-efi -delete
install -m755 /recipe/configure.sh scripts/GRMLBASE/70-rescue
# The live root is disposable. Skip per-file dpkg syncs only during installation.
echo 'echo force-unsafe-io > "$target/etc/dpkg/dpkg.cfg.d/build-io"' >> hooks/GRMLBASE/instsoft
# Kernel and initrd are already copied to the boot area by 01-linux.
printf '\nboot/vmlinuz-*\nboot/initrd.img-*\n' >> grml/squashfs-excludes
grub=media-files/GRMLBASE/boot/grub
find "$grub" -type f -delete
cp /recipe/grub.cfg "$grub/grub.cfg"
echo 'source ($root)/boot/grub/grub.cfg' > "$grub/loopback.cfg"
cd ../..

source/grml-live image-create -F -s trixie -c RESCUE --hostname rescue \
    --bootstrap-mirror-url http://deb.debian.org/debian \
    -g "grml-rescue-$arch" -i "grml-rescue-$arch.iso" "$PWD/out"
