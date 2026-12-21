"""Resolve upstream releases to exact files and publisher SHA-256 hashes."""

import json
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock
from urllib.parse import urljoin

ARCHES = ("amd64", "arm64")
TITLES = {
    "desktop": "Ubuntu Desktop",
    "server": "Ubuntu Server",
    "grml": "Grml Rescue (Linux Tools)",
    "hirens": "Hiren (Windows Tools)",
    "memtest": "Memtest86+",
    "windows": "Windows 11",
}
X86_ONLY = {"hirens"}
CURL = [
    "curl",
    "-q",
    "--fail",
    "--location",
    "--proto",
    "=https",
    "--connect-timeout",
    "20",
    "--retry",
    "3",
    "--show-error",
]


GRML_COMMIT = (Path(__file__).with_name("grml") / "grml-live.commit").read_text().strip()
GRML_SHA = re.compile("[a-f0-9]{40}")
GRML_TAG = re.compile(r"grml-\d{4}\.\d{2}\.\d{2}-\d+\.\d+")
_grml_lock = Lock()


@dataclass(frozen=True)
class GrmlBuild:
    arch: str
    commit: str
    key = "grml"

    def __post_init__(self):
        if self.arch not in ARCHES or not GRML_SHA.fullmatch(self.commit):
            raise ValueError("Grml needs a supported architecture and full grml-live commit SHA")

    @property
    def version(self):
        return self.commit[:12]

    @property
    def stem(self):
        return f"grml-{self.version}-{self.arch}"


@dataclass(frozen=True)
class Asset:
    key: str
    version: str
    arch: str
    url: str
    digest: str

    def __post_init__(self):
        if not re.fullmatch("[a-f0-9]{64}", self.digest):
            raise ValueError(f"Missing SHA-256 for {self.key} {self.version}")

    @property
    def stem(self):
        return f"{self.key}-{self.version}-{self.arch}"


@lru_cache(maxsize=64)
def fetch(url):
    result = subprocess.run(
        CURL + ["--silent", "--max-time", "45", url], check=True, capture_output=True, text=True
    )
    return result.stdout


def match(pattern, source, label):
    result = re.search(pattern, source, re.IGNORECASE)
    if not result:
        raise ValueError(f"Could not find {label} in the upstream release information")
    return result[1]


def checksum(url, filename):
    for line in fetch(url).splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and Path(fields[1].lstrip("*")).name == filename:
            return fields[0].lower()
    raise ValueError(f"No checksum for {filename} at {url}. Try another version.")


def ventoy(pin):
    ref = f"tags/v{pin}" if pin else "latest"
    release = json.loads(fetch(f"https://api.github.com/repos/ventoy/Ventoy/releases/{ref}"))
    version = release["tag_name"].removeprefix("v")
    name = f"ventoy-{version}-linux.tar.gz"
    for item in release["assets"]:
        if item["name"] == name:
            url = item["browser_download_url"]
            digest = (item.get("digest") or "").removeprefix("sha256:")
            if not digest:
                digest = checksum(urljoin(url, "sha256.txt"), name)
            return Asset("ventoy", version, "all", url, digest)
    raise ValueError(f"Missing release file {name}")


def grml_release(arch, pin):
    if pin and not pin.startswith("grml-"):
        pin = f"grml-{pin}"
    if pin and not GRML_TAG.fullmatch(pin):
        raise ValueError("Expected a Grml release tag or a full grml-live commit SHA")
    ref = f"tags/{pin}" if pin else "latest"
    api = f"https://api.github.com/repos/JosiahBull/rescue-usb/releases/{ref}"
    # Concurrent cache misses could otherwise see different latest releases.
    with _grml_lock:
        release = json.loads(fetch(api))
        tag = release["tag_name"]
        if not GRML_TAG.fullmatch(tag) or (pin and tag != pin):
            raise ValueError(f"Unexpected Grml release tag {tag}")
        files = {item["name"]: item for item in release["assets"]}
        name = f"grml-rescue-{arch}.iso"
        if name not in files or "SHA256SUMS" not in files:
            raise ValueError(
                f"Incomplete Grml release {tag}. Pin another tag or use --rebuild-grml."
            )
        digest = checksum(files["SHA256SUMS"]["browser_download_url"], name)
    item = files[name]
    if item.get("digest") and item["digest"] != f"sha256:{digest}":
        raise ValueError(f"GitHub and SHA256SUMS disagree for {name}")
    return Asset("grml", tag.removeprefix("grml-"), arch, item["browser_download_url"], digest)


def ubuntu_lts():
    versions = re.findall(
        r"^Version: ([0-9.]+) LTS\b",
        fetch("https://changelogs.ubuntu.com/meta-release-lts"),
        re.MULTILINE,
    )
    if not versions:
        raise ValueError("Ubuntu's LTS feed has no releases")
    return versions[-1]


def resolve(key, arch, pin=""):
    if key == "grml":
        if GRML_SHA.fullmatch(pin):
            return GrmlBuild(arch, pin)
        return grml_release(arch, pin)
    if pin and not re.fullmatch(r"\d+(?:\.\d+){1,3}|\d{2}H[12]", pin):
        raise ValueError("Enter a release version such as 26.04.1 or 13.03")
    if key in X86_ONLY and arch != "amd64":
        raise ValueError(f"{TITLES[key]} is only available for x86-64")
    if key == "ventoy":
        return ventoy(pin)
    if key in ("desktop", "server"):
        version = pin or ubuntu_lts()
        flavor = "desktop" if key == "desktop" else "live-server"
        name = f"ubuntu-{version}-{flavor}-{arch}.iso"
        base = (
            f"https://releases.ubuntu.com/{version}/"
            if arch == "amd64"
            else f"https://cdimage.ubuntu.com/ubuntu/releases/{version}/release/"
        )
        return Asset(key, version, arch, base + name, checksum(base + "SHA256SUMS", name))
    if key == "hirens":
        page = "https://www.hirensbootcd.org/download/"
        html = fetch(page)
        version = match(r"HBCD_PE_x64_v([\d.]+)\.iso", html, key)
        url = urljoin(page, match(r'href="([^"]*HBCD_PE_x64.iso)"', html, key))
        digest = match(r'id="sha256">([a-f0-9]{64})', html, key)
    elif key == "memtest":
        base = "https://memtest.org/"
        version = pin or match(r"/download/v([\d.]+)/mt86plus_", fetch(base), key)
        folder = f"{base}download/v{version}/"
        cpu = "x86_64" if arch == "amd64" else arch
        name = f"mt86plus_{version}_{cpu}.grub.iso.zip"
        return Asset(key, version, arch, folder + name, checksum(folder + "sha256sum.txt", name))
    elif key == "windows":
        url = "https://www.microsoft.com/en-us/software-download/windows11"
        if arch == "arm64":
            url += "arm64"
        html = fetch(url)
        version = match(r"Version\s+(\d{2}H[12])", html, key)
        digest = match(r"English\s+64-bit</td>\s*<td>([a-f0-9]{64})", html, key)
    else:
        raise ValueError(key)
    if pin and pin != version:
        raise ValueError(f"{TITLES[key]} publishes {version}. Supply a local ISO for {pin}.")
    return Asset(key, version, arch, url, digest.lower())
