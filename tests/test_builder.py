import io
import json
import os
import plistlib
import socket
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from FATtools import Volume

from rescue_usb import catalog, disks, layout


class BuilderTests(unittest.TestCase):
    def test_lts_point_release_and_explicit_pin(self):
        def release(url):
            if url.endswith("meta-release-lts"):
                return "Version: 24.04.5 LTS\nVersion: 26.04.1 LTS\n"
            version = url.split("/")[-3]
            return "a" * 64 + f" *ubuntu-{version}-live-server-arm64.iso"

        with patch.object(catalog, "fetch", release):
            latest = catalog.resolve("server", "arm64")
            pinned = catalog.resolve("server", "arm64", "24.04.5")
        self.assertEqual(latest.version, "26.04.1")
        self.assertEqual(pinned.version, "24.04.5")

    def test_architecture_filter_and_large_exfat_files(self):
        with tempfile.TemporaryDirectory() as folder:
            images = []
            for key, arch in [("grml", "amd64"), ("server", "arm64")]:
                asset = catalog.Asset(key, "local", arch, "", "b" * 64)
                path = Path(folder) / asset.stem
                with path.open("wb") as stream:
                    stream.truncate(9_000_000_000)
                images.append((asset, path))
            metadata, extents = layout.volume(1 << 20, 44 << 30, "Ventoy", images)
            self.assertGreaterEqual(extents[1][0] - extents[0][0], 9_000_000_000)
            root = Volume.openvolume(layout.Metadata(metadata))
            try:
                menu = json.loads(root.opendir("ventoy").open("ventoy.json").read())
                self.assertEqual(menu["image_list_aa64"], ["/ISO/server-local-arm64.iso"])
                self.assertEqual(menu["image_list_uefi"], ["/ISO/grml-local-amd64.iso"])
                for asset, _ in images:
                    file = root.opendir("ISO").open(asset.stem + ".iso")
                    self.assertEqual(file.File.filesize, 9_000_000_000)
            finally:
                root.flush()

    def test_storage_boot_sector_and_backup_agree(self):
        start = 42 << 30
        data, _ = layout.volume(start, layout.STORAGE, "STORAGE")
        self.assertEqual(struct.unpack_from("<QQ", data, 64), (start // 512, layout.STORAGE // 512))
        self.assertEqual(data[:6144], data[6144:12288])

    def test_linux_excludes_system_disks_and_rejects_replacement(self):
        disk = dict(
            type="disk",
            path="/dev/sdb",
            tran="usb",
            ro=False,
            mountpoints=[None],
            serial="first",
            size=64_000_000_000,
            model="Example",
            **{"log-sec": 512},
        )
        part = {"type": "part", "mountpoints": ["/"]}
        disk["children"] = [part]
        with (
            patch(
                "subprocess.check_output", side_effect=lambda *_: json.dumps({"blockdevices": [disk]})
            ),
            patch("os.stat") as stat,
            patch.object(Path, "read_text", return_value="1"),
        ):
            stat.return_value.st_ctime_ns = 123
            self.assertEqual(list(disks.linux_disks()), [])
            part["mountpoints"] = ["/media/user/Ventoy"]
            token = next(disks.linux_disks()).token()
            disk["serial"] = "second"
            with patch.object(disks, "drives", disks.linux_disks), self.assertRaises(ValueError):
                disks.selected(token)

    def test_interrupted_write_does_not_publish_partition_table(self):
        boot = bytearray(1 << 20)
        boot[510:512] = b"\x55\xaa"
        with tempfile.TemporaryFile() as stream:
            stream.truncate(8 << 20)
            with self.assertRaises(EOFError):
                disks.transfer(stream, 8 << 20, [(0, len(boot)), (len(boot), 512)], io.BytesIO(boot))
            stream.seek(510)
            self.assertEqual(stream.read(2), bytes(2))

    def test_invalid_extents_fail_before_writing(self):
        target = io.BytesIO(b"original")
        with self.assertRaises(ValueError):
            disks.transfer(target, 8 << 20, [(0, 1 << 20), (512, 512)], io.BytesIO())
        self.assertEqual(target.getvalue(), b"original")

    def test_wrong_checksum_is_rejected_and_partial_removed(self):
        from rescue_usb.download import download

        asset = catalog.Asset("server", "26.04.1", "arm64", "https://example.org/test.iso", "0" * 64)
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            with patch("subprocess.run") as curl:

                def bad_data(command, **kwargs):
                    Path(command[command.index("--output") + 1]).write_bytes(b"bad data")
                    return subprocess.CompletedProcess(command, 0)

                curl.side_effect = bad_data
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    download(asset, cache, asset.url)
            self.assertEqual(list(cache.iterdir()), [])

    def test_eject_after_verification_checks_identity_and_handles_missing_disk(self):
        drive = disks.Drive("/dev/disk4", "USB", 64_000_000_000, "id", ())
        with (
            patch.object(disks, "mac_media_id", side_effect=[74, 73]),
            patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "diskutil")) as run,
            patch("sys.stderr", new_callable=io.StringIO) as warnings,
        ):
            disks.eject_verified_mac(drive, 73)
            run.assert_not_called()
            disks.eject_verified_mac(drive, 73)
            run.assert_called_once_with(["/usr/sbin/diskutil", "eject", drive.path], check=True)
            self.assertEqual(warnings.getvalue().count("Write verified."), 2)

    def test_mac_authopen_receives_only_the_requested_descriptor(self):
        with tempfile.TemporaryFile() as device, patch("subprocess.Popen") as start:

            def send_device(command, stdin, stdout):
                self.assertEqual(
                    command,
                    ["/usr/libexec/authopen", "-stdoutpipe", "-o", str(os.O_RDWR), "/dev/rdisk4"],
                )
                self.assertEqual(stdin, subprocess.DEVNULL)
                socket.send_fds(stdout, [b"x"], [device.fileno()])
                return start.return_value

            start.side_effect = send_device
            start.return_value.__enter__.return_value.wait.return_value = 0
            with os.fdopen(disks.mac_open_device("/dev/rdisk4"), "r+b") as received:
                self.assertTrue(
                    os.path.samestat(os.fstat(received.fileno()), os.fstat(device.fileno()))
                )

    def test_mac_authopen_cancelled(self):
        with patch("subprocess.Popen") as start:
            start.return_value.__enter__.return_value.wait.return_value = 1
            with self.assertRaises(PermissionError):
                disks.mac_open_device("/dev/rdisk4")

    def test_mac_open_tracks_whole_media_and_rejects_remounts(self):
        drive = disks.Drive("/dev/disk4", "USB", 64_000_000_000, "id", ())
        media = {
            "BSD Name": "disk4",
            "Whole": True,
            "Writable": True,
            "Preferred Block Size": 512,
            "Size": drive.size,
            "IORegistryEntryID": 73,
        }
        mounts = "/dev/disk40s1 on /Volumes/Other (exfat)"

        def output(command, **kwargs):
            return mounts if command[0] == "/sbin/mount" else plistlib.dumps([media])

        with patch("subprocess.check_output", side_effect=output):
            identity = disks.mac_media_id(drive)
            disks.check_mac_open(drive, identity)
            media["IORegistryEntryID"] = 74
            with self.assertRaisesRegex(ValueError, "changed"):
                disks.check_mac_open(drive, identity)
            media["IORegistryEntryID"] = 73
            mounts = "/dev/disk4s1 on /Volumes/Ventoy (exfat)"
            with self.assertRaisesRegex(ValueError, "in use"):
                disks.check_mac_open(drive, identity)

    def test_mac_discovery_limits_selection_to_external_usb(self):
        info = {
            "BusProtocol": "USB",
            "DeviceNode": "/dev/disk7",
            "DeviceTreePath": "USB/port2",
            "MediaName": "Example",
            "Internal": False,
            "WholeDisk": True,
            "Writable": True,
            "DeviceBlockSize": 512,
            "VirtualOrPhysical": "Physical",
            "Size": 64_000_000_000,
        }
        listing = {"AllDisksAndPartitions": [{"DeviceIdentifier": "disk7"}]}

        def diskutil(command):
            return plistlib.dumps(listing if command[1] == "list" else info)

        with patch("subprocess.check_output", side_effect=diskutil), patch("os.stat") as stat:
            stat.return_value.st_ctime_ns = 111
            self.assertEqual(next(disks.mac_disks()).path, "/dev/disk7")
            info["Internal"] = True
            self.assertEqual(list(disks.mac_disks()), [])
            info["Internal"] = False
            info["BusProtocol"] = "Thunderbolt"
            self.assertEqual(list(disks.mac_disks()), [])
