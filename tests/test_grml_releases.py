import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rescue_usb import catalog, cli


class GrmlReleases(unittest.TestCase):
    def setUp(self):
        catalog.fetch.cache_clear()
        self.addCleanup(catalog.fetch.cache_clear)
        self.tag = "grml-2026.12.21-2.1"
        self.base = f"https://github.com/JosiahBull/rescue-usb/releases/download/{self.tag}/"
        self.api = "https://api.github.com/repos/JosiahBull/rescue-usb/releases/"
        self.args = SimpleNamespace(only=["grml"], arch="both", local={}, pin={}, rebuild_grml=False)
        ventoy = catalog.Asset("ventoy", "1", "all", "https://example.org", "0" * 64)
        self.enterContext(patch.object(catalog, "ventoy", return_value=ventoy))
        self.enterContext(patch.object(cli.console, "print"))
        self.files = [{"name": "SHA256SUMS", "browser_download_url": self.base + "SHA256SUMS"}]
        self.sums = ""
        for arch, digest in zip(catalog.ARCHES, ["a" * 64, "b" * 64], strict=True):
            name = f"grml-rescue-{arch}.iso"
            self.files.append(
                {
                    "name": name,
                    "browser_download_url": self.base + name,
                    "digest": "sha256:" + digest,
                }
            )
            self.sums += f"{digest}  {name}\n"

    def test_both_architectures_share_one_latest_release(self):
        def request(command, **kwargs):
            data = {
                self.api + "latest": json.dumps({"tag_name": self.tag, "assets": self.files}),
                self.base + "SHA256SUMS": self.sums,
            }
            return SimpleNamespace(stdout=data[command[-1]])

        with patch.object(catalog.subprocess, "run", side_effect=request) as curl:
            _, amd, arm = cli.releases(self.args)
        self.assertEqual(curl.call_count, 2)
        self.assertEqual(amd.url, self.base + "grml-rescue-amd64.iso")
        self.assertEqual(arm.url, self.base + "grml-rescue-arm64.iso")
        self.assertEqual([amd.digest, arm.digest], ["a" * 64, "b" * 64])

    def test_release_pin(self):
        metadata = json.dumps({"tag_name": self.tag, "assets": self.files})
        for pin in (self.tag, self.tag.removeprefix("grml-")):
            with patch.object(catalog, "fetch", side_effect=[metadata, self.sums]) as fetch:
                iso = catalog.resolve("grml", "arm64", pin)
            self.assertEqual(fetch.call_args_list[0].args, (self.api + "tags/" + self.tag,))
            self.assertEqual(iso.stem, self.tag + "-arm64")

    def test_tui_switching_to_local_build_clears_release_pin(self):
        with patch("sys.argv", ["rescue-usb", "--pin", f"grml={self.tag}"]):
            args = cli.options()
        with (
            patch.object(cli.q, "checkbox"),
            patch.object(cli.q, "select"),
            patch.object(cli, "ask", side_effect=[["grml"], "arm64", "grml", "go"]),
        ):
            cli.configure(args)
        self.assertNotIn("grml", args.pin)
        self.assertTrue(args.rebuild_grml)
        self.assertEqual(cli.releases(args)[1], catalog.GrmlBuild("arm64", catalog.GRML_COMMIT))

    def test_invalid_release_is_rejected(self):
        for files, sums, error in [
            (self.files[1:], self.sums, "Incomplete"),
            (self.files[:-1], self.sums, "Incomplete"),
            (self.files, "", "No checksum"),
            (self.files, self.sums.replace("b" * 64, "c" * 64), "disagree"),
        ]:
            metadata = json.dumps({"tag_name": self.tag, "assets": files})
            with (
                self.subTest(error=error),
                patch.object(catalog, "fetch", side_effect=[metadata, sums]),
                self.assertRaisesRegex(ValueError, error),
            ):
                catalog.resolve("grml", "arm64")

    def test_local_iso_and_rebuild_skip_release_lookup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(catalog, "fetch") as fetch:
            local = Path(tmp) / "custom.iso"
            local.write_bytes(bytes(32768))
            self.args.local["grml.amd64"] = str(local)
            self.args.rebuild_grml = True
            _, amd, arm = cli.releases(self.args)
            fetch.assert_not_called()
            self.assertEqual(amd.version, "local")
            self.assertEqual(arm, catalog.GrmlBuild("arm64", catalog.GRML_COMMIT))
