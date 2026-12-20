"""Resolve upstream releases to exact files and publisher SHA-256 hashes."""

import json
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin

ARCHES = ("amd64", "arm64")
TITLES = {
    "desktop": "Ubuntu Desktop",
    "server": "Ubuntu Server",
    "systemrescue": "SystemRescue",
    "rescuezilla": "Rescuezilla",
    "hirens": "Hiren's BootCD PE",
    "memtest": "Memtest86+",
    "windows": "Windows 11",
}
X86_ONLY = {"systemrescue", "rescuezilla", "hirens"}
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


def github(key, pin):
    repo = "ventoy/Ventoy" if key == "ventoy" else "rescuezilla/rescuezilla"
    tag = ("v" if key == "ventoy" else "") + pin
    ref = f"tags/{tag}" if pin else "latest"
    release = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases/{ref}"))
    version = release["tag_name"].removeprefix("v")
    if key == "ventoy":
        name = f"ventoy-{version}-linux.tar.gz"
    else:
        name = match(r"(rescuezilla-[\w.-]+-64bit[\w.-]*\.iso)", release["body"], key)
    for item in release["assets"]:
        if item["name"] == name:
            url = item["browser_download_url"]
            digest = (item.get("digest") or "").removeprefix("sha256:")
            if not digest:
                sums = "sha256.txt" if key == "ventoy" else "SHA256SUM"
                digest = checksum(urljoin(url, sums), name)
            return Asset(key, version, "all" if key == "ventoy" else "amd64", url, digest)
    raise ValueError(f"Missing release file {name}")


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
    if pin and not re.fullmatch(r"\d+(?:\.\d+){1,3}|\d{2}H[12]", pin):
        raise ValueError("Enter a release version such as 26.04.1 or 13.03")
    if key in X86_ONLY and arch != "amd64":
        raise ValueError(f"{TITLES[key]} is only available for x86-64")
    if key in ("ventoy", "rescuezilla"):
        return github(key, pin)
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
    if key == "systemrescue":
        base = "https://www.system-rescue.org/"
        version = pin or match(r"systemrescue-([\d.]+)-amd64.iso", fetch(base + "Download/"), key)
        name = f"systemrescue-{version}-amd64.iso"
        path = f"releases/{version}/{name}"
        return Asset(
            key,
            version,
            arch,
            "https://fastly-cdn.system-rescue.org/" + path,
            checksum(base + path + ".sha256", name),
        )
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
