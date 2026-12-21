"""USB discovery and the narrowly scoped privileged writer. Standard library only."""

import hashlib
import json
import os
import plistlib
import re
import socket
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Drive:
    path: str
    name: str
    size: int
    identity: str
    mounted: tuple[str, ...]

    def token(self):
        info = asdict(self)
        del info["mounted"]
        return json.dumps(info, sort_keys=True)


def mac_disks():
    def diskutil(*args):
        return plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil", *args]))

    data = diskutil("list", "-plist", "external", "physical")
    for disk in data["AllDisksAndPartitions"]:
        node = disk["DeviceIdentifier"]
        if not re.fullmatch(r"disk\d+", node):
            continue
        info = diskutil("info", "-plist", node)
        if (
            info["BusProtocol"] != "USB"
            or info["Internal"]
            or not info["WholeDisk"]
            or not info["Writable"]
            or info["DeviceBlockSize"] != 512
            or info["VirtualOrPhysical"] != "Physical"
        ):
            continue
        parts = disk.get("Partitions", [])
        mounts = tuple(p["MountPoint"] for p in [disk, *parts] if p.get("MountPoint"))
        if any(not m.startswith("/Volumes/") for m in mounts):
            continue
        identity = [
            info["DeviceTreePath"],
            os.stat(info["DeviceNode"]).st_ctime_ns,
            [(p["Size"], p.get("VolumeUUID")) for p in parts],
        ]
        yield Drive(info["DeviceNode"], info["MediaName"], info["Size"], str(identity), mounts)


def linux_disks():
    columns = "PATH,TYPE,TRAN,MODEL,SERIAL,SIZE,RO,LOG-SEC,MOUNTPOINTS"
    data = json.loads(subprocess.check_output(["lsblk", "--bytes", "--json", "--tree", "-o", columns]))
    for disk in data["blockdevices"]:
        path = disk["path"]
        if (
            disk["type"] != "disk"
            or disk["tran"] != "usb"
            or disk["ro"]
            or disk["log-sec"] != 512
            or not re.fullmatch(r"/dev/sd[a-z]+", path)
        ):
            continue
        parts = disk.get("children", [])
        if any(p["type"] != "part" or p.get("children") for p in parts):
            continue
        mounts = tuple(m for p in [disk, *parts] for m in p["mountpoints"] if m)
        if any(not m.startswith(("/media/", "/mnt/", "/run/media/")) for m in mounts):
            continue
        sysfs = Path("/sys/class/block") / Path(path).name
        sequence = sysfs / "diskseq"
        identity = [
            disk["serial"],
            str(sysfs.resolve()),
            os.stat(path).st_ctime_ns,
            sequence.read_text().strip() if sequence.exists() else None,
        ]
        yield Drive(path, disk["model"] or "USB", disk["size"], str(identity), mounts)


def drives():
    return list(mac_disks() if sys.platform == "darwin" else linux_disks())


def selected(token):
    for drive in drives():
        if drive.token() == token:
            return drive
    raise ValueError("Selected USB changed or disappeared. Select it again.")


def mac_media_id(drive):
    """Track the physical media even when macOS detaches its partition objects."""
    media = plistlib.loads(
        subprocess.check_output(["/usr/sbin/ioreg", "-a", "-r", "-c", "IOMedia"])
    )
    matches = [
        entry["IORegistryEntryID"]
        for entry in media
        if entry.get("BSD Name") == Path(drive.path).name
        and entry.get("Whole")
        and entry.get("Writable")
        and entry.get("Preferred Block Size") == 512
        and entry.get("Size") == drive.size
    ]
    if len(matches) != 1:
        raise ValueError("Cannot identify physical USB media")
    return matches[0]


def check_mac_open(drive, media_id):
    # Opening a whole device for writing can hide all partitions from diskutil.
    # Recheck the IOKit object and the kernel mount list while holding the fd.
    mounts = subprocess.check_output(["/sbin/mount"], text=True)
    device = re.escape(drive.path)
    if re.search(rf"^{device}(?:s[0-9]+)* on ", mounts, re.MULTILINE):
        raise ValueError("USB is still in use")
    if mac_media_id(drive) != media_id:
        raise ValueError("Physical USB media changed before write")


def mac_open_device(node):
    """Ask macOS for access to one device without running Python as root."""
    receiver, sender = socket.socketpair()
    with (
        receiver,
        sender,
        subprocess.Popen(
            ["/usr/libexec/authopen", "-stdoutpipe", "-o", str(os.O_RDWR), node],
            stdin=subprocess.DEVNULL,
            stdout=sender,
        ) as proc,
    ):
        sender.close()
        _, descriptors, _, _ = socket.recv_fds(receiver, 64, 1)
        if proc.wait() or len(descriptors) != 1:
            for fd in descriptors:
                os.close(fd)
            raise PermissionError(f"macOS did not grant access to {node}")
        return descriptors[0]


def open_usb(token):
    drive = selected(token)
    mac = sys.platform == "darwin"
    if mac:
        media_id = mac_media_id(drive)
        subprocess.run(
            ["/usr/sbin/diskutil", "unmountDisk", drive.path], stdout=sys.stderr, check=True
        )
        node = drive.path.replace("/dev/disk", "/dev/rdisk")
    else:
        for mount in sorted(drive.mounted, key=len, reverse=True):
            subprocess.run(["umount", "--", mount], check=True)
        node = drive.path
    if selected(token).mounted:
        raise ValueError("USB is still in use")
    flags = os.O_RDWR | os.O_NOFOLLOW
    before = os.stat(node, follow_symlinks=False)
    if mac and os.geteuid():
        fd = mac_open_device(node)
    else:
        fd = os.open(node, flags if mac else flags | os.O_EXCL)
    try:
        opened = os.fstat(fd)
        mode = opened.st_mode
        if not (stat.S_ISCHR(mode) if mac else stat.S_ISBLK(mode)):
            raise ValueError("Invalid device node")
        if mac:
            check_mac_open(drive, media_id)
        elif selected(token).mounted:
            raise ValueError("USB is still in use")
        if (
            not os.path.samestat(before, opened)
            or before.st_rdev != opened.st_rdev
            or not os.path.samestat(os.stat(node, follow_symlinks=False), opened)
        ):
            raise ValueError("Device changed before write")
        return os.fdopen(fd, "r+b", buffering=0)
    except BaseException:
        os.close(fd)
        raise


def write_all(target, data):
    remaining = memoryview(data)
    while remaining:
        written = target.write(remaining)
        if not written:
            raise OSError("Short write")
        remaining = remaining[written:]


def transfer(target, size, regions, source):
    """Verify every region before committing the partition table."""
    end = 0
    for offset, length in regions:
        if offset < end or length <= 0 or offset % 512 or length % 512 or offset + length > size:
            raise ValueError("Invalid disk region")
        end = offset + length
    if regions[0][0] != 0 or regions[0][1] != 1 << 20:
        raise ValueError("Missing Ventoy boot area")
    boot = source.read(1 << 20)
    if len(boot) != 1 << 20 or boot[510:512] != b"\x55\xaa":
        raise ValueError("Incomplete boot area")
    target.seek(0)
    write_all(target, bytes(len(boot)))
    target.seek(size - 34 * 512)
    write_all(target, bytes(34 * 512))  # Clear stale backup GPT.
    hashes = []
    for offset, length in regions[1:]:
        target.seek(offset)
        digest = hashlib.sha256()
        remaining = length
        while remaining:
            chunk = source.read(min(4 << 20, remaining))
            if not chunk:
                raise EOFError("Interrupted transfer")
            write_all(target, chunk)
            digest.update(chunk)
            remaining -= len(chunk)
        hashes.append(digest.digest())
    os.fsync(target.fileno())
    total = sum(length for _, length in regions[1:])
    done = 0
    for (offset, length), expected in zip(regions[1:], hashes):
        target.seek(offset)
        digest = hashlib.sha256()
        remaining = length
        while remaining:
            chunk = target.read(min(4 << 20, remaining))
            if not chunk:
                raise EOFError("Short read during verification")
            digest.update(chunk)
            remaining -= len(chunk)
            done += len(chunk)
            if sys.stdout.isatty():
                print(f"\rVerifying  {done / total:6.1%}", end="", flush=True)
        if digest.digest() != expected:
            raise OSError(f"Read-back failed at offset {offset}")
    print()
    target.seek(0)
    write_all(target, boot)
    os.fsync(target.fileno())
    target.seek(0)
    if target.read(len(boot)) != boot:
        raise OSError("Boot area verification failed")


def eject_verified_mac(drive, media_id):
    # Closing the raw device can make the disk disappear before diskutil runs.
    # Never eject a different disk or report a verified write as a failed one.
    try:
        if mac_media_id(drive) != media_id:
            raise ValueError("device identity changed")
        subprocess.run(["/usr/sbin/diskutil", "eject", drive.path], check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(
            f"Write verified. Could not confirm ejection of {drive.path} ({exc}). "
            "If the USB is still mounted, eject it in Finder before unplugging.",
            file=sys.stderr,
        )


if __name__ == "__main__":
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    if sys.argv[1] == "--image":
        size = int(sys.argv[3])
        regions = json.loads(sys.stdin.buffer.readline(65536))
        path = Path(sys.argv[2])
        with path.open("x+b", buffering=0) as image:
            try:
                image.truncate(size)
                transfer(image, size, regions, sys.stdin.buffer)
            except BaseException:
                if path.exists() and os.path.samestat(path.stat(), os.fstat(image.fileno())):
                    path.unlink()
                raise
        sys.exit(0)
    token = sys.argv[1]
    drive = selected(token)
    regions = json.loads(sys.stdin.buffer.readline(65536))
    if sys.platform == "darwin":
        media_id = mac_media_id(drive)
    with open_usb(token) as device:
        transfer(device, drive.size, regions, sys.stdin.buffer)
    if sys.platform == "darwin":
        eject_verified_mac(drive, media_id)
    else:
        subprocess.run(["blockdev", "--rereadpt", drive.path], check=True)
