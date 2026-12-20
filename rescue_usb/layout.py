"""Build Ventoy's 512-byte MBR layout and two exFAT volumes without mounting them."""

import io
import json
import lzma
import os
import struct
import tarfile

from FATtools import Volume, mkfat

from .catalog import TITLES

MIB = 1 << 20
ESP = 32 * MIB
CLUSTER = 128 * 1024
STORAGE = 16_000_000_000


class Metadata(io.BytesIO):
    """FATtools expects these two disk attributes on an in-memory volume."""

    mode = "r+b"
    mbr = None


def boot_files(archive):
    # Match VentoyWorker.sh's MBR path, including the default signed EFI loader.
    with tarfile.open(archive, "r:gz") as tar:

        def read(suffix):
            member = next((m for m in tar.getmembers() if m.name.endswith("/" + suffix)), None)
            if not member or not member.isfile():
                raise ValueError(f"Missing {suffix} in Ventoy release")
            data = tar.extractfile(member).read()
            return lzma.decompress(data) if suffix.endswith(".xz") else data

        boot = bytearray(read("boot/boot.img"))
        core = read("boot/core.img.xz")
        efi = read("ventoy/ventoy.disk.img.xz")
    if (
        len(boot) != 512
        or boot[-2:] != b"\x55\xaa"
        or len(core) != MIB - 512
        or len(efi) != ESP
        or efi[510:512] != b"\x55\xaa"
    ):
        raise ValueError("Unsupported Ventoy boot image layout")
    boot[384:400] = os.urandom(16)
    boot[440:444] = os.urandom(4)
    boot[446:510] = bytes(64)
    return boot, core, efi


def menu(images):
    entries = {"amd64": [], "arm64": []}
    aliases = []
    for asset, _ in images:
        path = f"/ISO/{asset.stem}.iso"
        entries[asset.arch].append(path)
        aliases.append({"image": path, "alias": f"{TITLES[asset.key]} {asset.version}"})
    return json.dumps(
        {
            "image_list_uefi": entries["amd64"],
            "image_list_legacy": entries["amd64"],
            "image_list_aa64": entries["arm64"],
            "menu_alias": aliases,
        },
        indent=2,
    ).encode()


def volume(start, size, label, images=()):
    stream = Metadata()
    if mkfat.exfat_mkfs(stream, size, params={"wanted_cluster": CLUSTER}):
        raise ValueError(f"Cannot format {label}")
    root = Volume.openvolume(stream)
    files = []
    try:
        root.label(label)
        if images:
            config = root.mkdir("ventoy").create("ventoy.json")
            config.write(menu(images))
            config.close()
            folder = root.mkdir("ISO")
            # Reserve contiguous extents. The writer streams each ISO directly to
            # its assigned offset, so even a 64 GB layout needs only MiB of RAM.
            for asset, path in images:
                length = path.stat().st_size
                clusters = (length + CLUSTER - 1) // CLUSTER
                handle = folder.create(asset.stem + ".iso", clusters)
                handle.ftruncate(length)
                if len(handle.File.runs) != 1 or not handle.File.nofat:
                    raise ValueError("Expected a contiguous exFAT allocation")
                offset = root.boot.cl2offset(handle.File.start)
                handle.close()
                files.append((start + offset, path))
    finally:
        root.flush()
    data = bytearray(stream.getvalue())
    # In-memory mkfs assumes LBA 2048. Fix the additional partition and its
    # backup boot region, including checksums and a distinct volume serial.
    struct.pack_into("<Q", data, 64, start // 512)
    data[100:104] = os.urandom(4)
    checksum = root.boot.GetChecksum(data[: 11 * 512])
    data[11 * 512 : 12 * 512] = struct.pack("<I", checksum) * 128
    data[12 * 512 : 24 * 512] = data[: 12 * 512]
    return data, files


def plan(size, storage, archive, images, scratch):
    if size % 512 or size >= 1 << 41 or storage < 0 or storage % 4096:
        raise ValueError("Requires a drive below 2 TiB with 512-byte sectors")
    end = size // 4096 * 4096
    esp_start = end - storage - ESP
    capacity = esp_start - MIB
    needed = sum(path.stat().st_size + CLUSTER for _, path in images)
    if capacity < max(128 * MIB, needed + 8 * MIB + capacity // 20000):
        raise ValueError("Drive too small. Disable the storage volume or select fewer images.")
    boot, core, efi = boot_files(archive)
    parts = [(MIB, capacity, 0x07), (esp_start, ESP, 0xEF)]
    if storage:
        parts.append((esp_start + ESP, storage, 0x07))
    for index, (start, length, kind) in enumerate(parts):
        # LBA addressing with saturated CHS fields.
        struct.pack_into(
            "<B3sB3sII",
            boot,
            446 + index * 16,
            0x80 if index == 0 else 0,
            b"\xfe\xff\xff",
            kind,
            b"\xfe\xff\xff",
            start // 512,
            length // 512,
        )

    def stage(name, offset, data):
        path = scratch / name
        path.write_bytes(data)
        return offset, path

    metadata, files = volume(MIB, capacity, "Ventoy", images)
    extents = [
        stage("boot", 0, boot + core),
        stage("ventoy", MIB, metadata),
        *files,
        stage("efi", esp_start, efi),
    ]
    if storage:
        start = esp_start + ESP
        data, _ = volume(start, storage, "STORAGE")
        extents.append(stage("storage", start, data))
    bound = 0
    for offset, path in extents:
        if offset < bound or offset % 512 or path.stat().st_size % 512:
            raise ValueError(f"Invalid or unaligned image extent for {path.name}")
        bound = offset + path.stat().st_size
    if bound > end:
        raise ValueError("Image extends past the end of the drive")
    return extents
