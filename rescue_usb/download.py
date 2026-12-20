"""Download into a private cache and verify before exposing files to the installer."""

import hashlib
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from .catalog import CURL


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def windows_link(url):
    """Use the public Microsoft download form for a temporary English US link."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as driver:
        chrome = next(
            (
                path
                for path in (
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    shutil.which("google-chrome"),
                    shutil.which("chromium"),
                    driver.chromium.executable_path,
                )
                if path and Path(path).is_file()
            ),
            None,
        )
        if not chrome:
            raise RuntimeError("Chrome or Chromium required for automatic Windows links")
        browser = driver.chromium.launch(executable_path=chrome)
        try:
            page = browser.new_page()
            page.set_default_timeout(20000)
            page.goto(url, wait_until="domcontentloaded")
            page.locator("#product-edition").select_option(index=1)
            page.locator("#submit-product-edition").click()
            page.locator("#product-languages").select_option(label="English (United States)")
            page.locator("#submit-sku").click()
            link = page.locator('#download-links a[href*=".iso" i]').first
            link.wait_for()
            return link.get_attribute("href")
        finally:
            browser.close()


def cache_file(asset, cache):
    suffix = {"ventoy": ".tar.gz", "memtest": ".zip"}.get(asset.key, ".iso")
    return cache / (asset.digest + suffix)


def content_length(url):
    # Some mirrors disable HEAD. Leave these out of the lower bound.
    result = subprocess.run(
        CURL + ["--silent", "--head", "--max-time", "20", "--retry", "0", url],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        return None
    headers = result.stdout.strip().split(b"\r\n\r\n")[-1]
    match = re.search(rb"^Content-Length:\s*(\d+)", headers, re.IGNORECASE | re.MULTILINE)
    return int(match[1]) if match else None


def download(asset, cache, url):
    target = cache_file(asset, cache)
    # A missing URL means the cache was already verified during preflight.
    if url and target.exists():
        target.unlink()
    if not target.exists():
        partial = target.with_suffix(".part")
        if not url or not url.startswith("https://"):
            raise ValueError("Expected an HTTPS download link")
        command = CURL + [
            "--speed-limit",
            "1024",
            "--speed-time",
            "90",
            "--progress-bar",
            "--output",
            str(partial),
        ]
        if partial.exists() and sha256(partial) == asset.digest:
            partial.replace(target)
        else:
            result = subprocess.run(command + ["--continue-at", "-", url], check=False)
            if result.returncode in (33, 36):
                result = subprocess.run(command + [url], check=False)
            if result.returncode:
                raise RuntimeError(
                    f"Download failed (curl {result.returncode}). Check /tmp space and retry."
                )
            if sha256(partial) != asset.digest:
                partial.unlink()
                raise ValueError(f"Wrong SHA-256 for {asset.stem}. Discarded download.")
            partial.replace(target)
    if asset.key != "memtest":
        return target
    with zipfile.ZipFile(target) as archive:
        images = [entry for entry in archive.infolist() if entry.filename.endswith(".iso")]
        if len(images) != 1 or images[0].file_size > 128 << 20:
            raise ValueError("Unexpected Memtest86+ archive contents")
        iso = cache / (asset.stem + ".iso")
        with archive.open(images[0]) as source, iso.open("wb") as dest:
            shutil.copyfileobj(source, dest)
        return iso


def customize(source, recipe, cache):
    """Add ISO files and an XZ-compressed SystemRescue module to the original ISO."""
    additions = recipe / "iso_add"
    overlay = recipe / "build_into_srm"
    if not (additions.is_dir() or overlay.is_dir()):
        raise ValueError("Recipe needs iso_add/ or build_into_srm/")
    if (recipe / "iso_delete").exists() or any(overlay.glob(".squashfs-*")):
        raise ValueError(
            "This builder supports additions only. Supply a prebuilt ISO for other recipes."
        )
    dest = cache / "custom-systemrescue.iso"
    if source.resolve() == dest.resolve():
        raise ValueError("Choose a separate base ISO")
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        work = Path(tmp)
        output = work / "result.iso"
        command = ["xorriso", "-abort_on", "FAILURE", "-indev", str(source), "-outdev", str(output)]
        if additions.is_dir():
            command.extend(["-map", str(additions.resolve()), "/"])
        if overlay.is_dir():
            module = work / "customize.srm"
            subprocess.run(
                [
                    "mksquashfs",
                    str(overlay.resolve()),
                    str(module),
                    "-noappend",
                    "-all-root",
                    "-comp",
                    "xz",
                    "-b",
                    "1M",
                    "-no-xattrs",
                ],
                check=True,
            )
            config = work / "200-customize.yaml"
            config.write_text("global:\n    loadsrm: true\n")
            command.extend(
                [
                    "-map",
                    str(module),
                    "/sysresccd/customize.srm",
                    "-map",
                    str(config),
                    "/sysrescue.d/200-customize.yaml",
                ]
            )
        command.extend(["-boot_image", "any", "replay", "-commit", "-end"])
        subprocess.run(command, check=True)
        output.replace(dest)
    return dest
