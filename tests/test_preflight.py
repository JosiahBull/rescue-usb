import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rescue_usb import catalog, cli, disks, grml_build
from rescue_usb.download import cache_file, sha256


class PreflightTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.args = SimpleNamespace(
            cache=self.cache, image=None, download_only=True, rebuild_grml=False
        )
        self.windows = [
            catalog.Asset("windows", "26H2", arch, "https://example.org", digest)
            for arch, digest in zip(catalog.ARCHES, cli.WINDOWS_BYTES, strict=True)
        ]

    def test_insufficient_space_precedes_browser_and_prompt(self):
        ubuntu = catalog.Asset("server", "26.04", "amd64", "https://example.org/iso", "1" * 64)
        self.args.download_only = False
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch.object(cli, "ask") as prompt,
            patch.object(cli, "content_length", return_value=20 * cli.GIB),
            patch.object(cli.shutil, "disk_usage", return_value=SimpleNamespace(free=27 * cli.GIB)),
            patch.object(cli, "windows_link") as browser,
            self.assertRaisesRegex(ValueError, "Insufficient cache"),
        ):
            cli.preflight([*self.windows, ubuntu], self.args)
        browser.assert_not_called()
        prompt.assert_not_called()

    def test_skip_verified_cache_and_count_partial_before_link(self):
        tmp = self.cache / "sample"
        tmp.write_bytes(b"downloaded")
        hit = catalog.Asset("windows", "local-cache", "arm64", "https://unused", sha256(tmp))
        tmp.rename(cache_file(hit, self.cache))
        pending = self.windows[0]
        with cache_file(pending, self.cache).with_suffix(".part").open("wb") as partial:
            partial.truncate(7 * cli.GIB)
        with (
            patch.object(cli.shutil, "disk_usage", return_value=SimpleNamespace(free=2 * cli.GIB)),
            patch.object(cli, "windows_link", return_value="https://temporary") as browser,
            patch.object(cli, "content_length", return_value=cli.WINDOWS_BYTES[pending.digest]),
        ):
            self.assertEqual(
                cli.preflight([hit, pending], self.args), {pending: "https://temporary"}
            )
        browser.assert_called_once_with(pending.url)

    def test_new_windows_release_rechecks_real_size(self):
        new = catalog.Asset("windows", "27H2", "amd64", "https://example.org", "f" * 64)
        with (
            patch.object(cli.shutil, "disk_usage", return_value=SimpleNamespace(free=8 * cli.GIB)),
            patch.object(cli, "windows_link", return_value="https://temporary"),
            patch.object(cli, "content_length", return_value=10 * cli.GIB),
            self.assertRaisesRegex(ValueError, "Insufficient cache"),
        ):
            cli.preflight([new], self.args)

    def test_usb_confirmation_precedes_sudo_and_write(self):
        drive = disks.Drive("/dev/disk4", "SanDisk", 61_500_000_000, "id", ("/Volumes/Ventoy",))
        with (
            patch.object(cli.console, "print"),
            patch.object(cli.q, "text"),
            patch.object(cli.os, "geteuid", return_value=501),
            patch.object(cli.sys, "platform", "linux"),
            patch.object(disks, "selected", return_value=drive),
            patch.object(cli, "ask", side_effect=["no", "ERASE /dev/disk4"]),
            patch.object(cli.subprocess, "run") as auth,
            patch.object(cli, "write") as write,
        ):
            with self.assertRaises(KeyboardInterrupt):
                cli.install_usb(drive, [], [], cli.STORAGE)
            auth.assert_not_called()
            write.assert_not_called()
            cli.install_usb(drive, [], [], cli.STORAGE)
            auth.assert_called_once_with(["sudo", "-v"], check=True)
            command = write.call_args.args[0]
            self.assertEqual(command[:3], ["sudo", "-n", "--"])
            self.assertEqual(command[-2:], [disks.__file__, drive.token()])

    def test_mac_explains_specific_device_without_sudo(self):
        drive = disks.Drive("/dev/disk4", "SanDisk", 61_500_000_000, "id", ())
        with (
            patch.object(cli.console, "print") as message,
            patch.object(cli.q, "text"),
            patch.object(cli.os, "geteuid", return_value=501),
            patch.object(cli.sys, "platform", "darwin"),
            patch.object(disks, "selected", return_value=drive),
            patch.object(cli, "ask", return_value="ERASE /dev/disk4"),
            patch.object(cli.subprocess, "run") as auth,
            patch.object(cli, "write") as write,
        ):
            cli.install_usb(drive, [], [], cli.STORAGE)
            self.assertIn("authopen", str(message.call_args_list))
            self.assertIn("/dev/rdisk4", str(message.call_args_list))
            auth.assert_not_called()
            self.assertEqual(write.call_args.args[0][0], cli.sys.executable)

    def test_grml_commit_uses_verified_local_cache_per_architecture(self):
        for arch in catalog.ARCHES:
            request = catalog.resolve("grml", arch, catalog.GRML_COMMIT)
            self.assertIsInstance(request, catalog.GrmlBuild)
            self.assertIsNone(grml_build.cached(request, self.cache))
            path = grml_build.output_path(request, self.cache)
            path.write_bytes(b"iso")
            path.with_suffix(".iso.sha256").write_text(sha256(path))
            asset, iso = grml_build.stage(request, self.cache)
            self.assertEqual((asset.digest, iso), (sha256(path), path))
            path.write_bytes(b"changed")
            self.assertIsNone(grml_build.cached(request, self.cache))
        with self.assertRaises(ValueError):
            catalog.resolve("grml", "amd64", "../not-a-revision")
