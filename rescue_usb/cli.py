"""Interactive rescue drive builder."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import questionary as q
from rich.console import Console
from rich.progress import Progress
from rich.table import Table

from . import disks, grml_build
from .catalog import (
    ARCHES,
    GRML_COMMIT,
    GRML_SHA,
    TITLES,
    X86_ONLY,
    Asset,
    GrmlBuild,
    resolve,
)
from .download import (
    cache_file,
    content_length,
    download,
    sha256,
    windows_link,
)
from .layout import STORAGE, plan

console = Console(highlight=False)
GIB = 1 << 30
DEFAULT_CACHE = Path(f"/tmp/rescue-usb-{os.getuid()}")


def ask(prompt):
    answer = prompt.unsafe_ask()
    if answer is None:
        raise KeyboardInterrupt
    return answer


def options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only", nargs="+", choices=TITLES, help="select tools without the checklist"
    )
    parser.add_argument("--arch", choices=(*ARCHES, "both"), default="both")
    parser.add_argument("--pin", action="append", default=[], metavar="TOOL=VERSION")
    parser.add_argument("--local", action="append", default=[], metavar="TOOL.ARCH=ISO")
    parser.add_argument(
        "--cache", type=Path, default=DEFAULT_CACHE, help="private download directory"
    )
    parser.add_argument(
        "--rebuild-grml",
        action="store_true",
        help="build Grml locally with Docker instead of downloading a release",
    )
    parser.add_argument("--no-storage", action="store_true", help="use the full disk for Ventoy")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--list", action="store_true", help="resolve releases only")
    modes.add_argument("--download-only", action="store_true")
    modes.add_argument(
        "--image", type=Path, help="write a new sparse disk image, bypassing USB selection"
    )
    parser.add_argument("--size-gb", type=int, default=64, help="decimal GB for --image")
    args = parser.parse_args()
    try:
        args.pin = dict(item.split("=", 1) for item in args.pin)
        args.local = dict(item.split("=", 1) for item in args.local)
    except ValueError:
        parser.error("Use KEY=VALUE for overrides")
    if args.pin.keys() - {*TITLES, "ventoy", "ubuntu"}:
        parser.error("Unknown version override")
    if args.rebuild_grml and args.pin.get("grml") and not GRML_SHA.fullmatch(args.pin["grml"]):
        parser.error("Use a full grml-live commit SHA with --rebuild-grml or remove --rebuild-grml")
    allowed = {f"{k}.{a}" for k in TITLES for a in ARCHES if a == "amd64" or k not in X86_ONLY}
    if args.local.keys() - allowed:
        parser.error("Use a supported local image key such as grml.amd64")
    return args


def configure(args):
    if args.only or args.list:
        return
    title_width = max(map(len, TITLES.values()))
    labels = [
        q.Choice(
            f"{title:<{title_width}}  {'x86-64 only' if key in X86_ONLY else 'x86-64 + ARM64'}",
            value=key,
            checked=True,
        )
        for key, title in TITLES.items()
    ]
    args.only = ask(
        q.checkbox(
            "Include on the drive",
            choices=labels,
            validate=lambda values: bool(values) or "Select at least one tool",
        )
    )
    args.arch = ask(
        q.select(
            "Target computers",
            choices=[
                q.Choice("Intel / AMD and ARM64 UEFI", "both"),
                q.Choice("Intel / AMD", "amd64"),
                q.Choice("ARM64 UEFI", "arm64"),
            ],
            default=args.arch,
        )
    )
    while True:
        choices = [
            q.Choice("Resolve releases and review downloads", "go"),
            q.Choice("Change a version or supply a local ISO", "edit"),
        ]
        choices.append(q.Choice(f"Download cache  ·  {args.cache}", "cache"))
        storage = "off" if args.no_storage else "16 GB exFAT"
        choices.append(q.Choice(f"Toggle separate storage volume  ·  {storage}", "storage"))
        pin = args.pin.get("grml", "")
        local_build = args.rebuild_grml or bool(GRML_SHA.fullmatch(pin))
        if "grml" in args.only:
            mode = "local Docker build" if local_build else "GitHub release"
            if pin:
                mode += f" ({pin})"
            choices.append(q.Choice(f"Grml  ·  {mode}", "grml"))
        action = ask(q.select("Build options", choices=choices))
        if action == "go":
            return
        if action == "cache":
            folder = ask(
                q.path("Private cache directory", default=str(args.cache), only_directories=True)
            )
            args.cache = Path(folder) if folder else DEFAULT_CACHE
        if action == "storage":
            args.no_storage = not args.no_storage
        if action == "grml":
            args.rebuild_grml = not local_build
            args.pin.pop("grml", None)
        if action == "edit":
            key = ask(q.select("Release to override", choices=["ventoy", *args.only]))
            prompt = (
                "Release tag, full grml-live commit SHA for Docker, local ISO path, or blank for latest"
                if key == "grml"
                else "Version, local ISO path, or blank for latest (Ubuntu LTS)"
            )
            override = ask(q.text(prompt)).strip()
            if key != "ventoy" and override.lower().endswith(".iso"):
                arch = "amd64" if key in X86_ONLY else args.arch
                if arch == "both":
                    arch = ask(q.select("Architecture of this ISO", choices=list(ARCHES)))
                args.local[f"{key}.{arch}"] = override
            else:
                args.pin[key] = override
                if key == "grml":
                    args.rebuild_grml = False
                for arch in ARCHES:
                    args.local.pop(f"{key}.{arch}", None)


def releases(args):
    def lookup(item):
        key, arch = item
        local = args.local.get(f"{key}.{arch}")
        if local:
            path = Path(local).expanduser().resolve()
            if not path.is_file() or path.suffix.lower() != ".iso" or path.stat().st_size < 32768:
                raise ValueError(f"Invalid local ISO {path}")
            return Asset(key, "local", arch, str(path), sha256(path))
        if key == "grml" and args.rebuild_grml:
            return GrmlBuild(arch, args.pin.get(key) or GRML_COMMIT)
        default = args.pin.get("ubuntu", "") if key in ("desktop", "server") else ""
        return resolve(key, arch, args.pin.get(key, default))

    targets = ARCHES if args.arch == "both" else (args.arch,)
    requests = [("ventoy", "all")]
    for key in dict.fromkeys(args.only or TITLES):
        for arch in targets:
            if key in X86_ONLY and arch == "arm64":
                console.print(f"[yellow]x86-64 only[/]  {TITLES[key]}")
                continue
            requests.append((key, arch))
    if len(requests) == 1:
        raise ValueError("Select at least one tool for this architecture")
    with console.status("Resolving versions and checksums…"), ThreadPoolExecutor(4) as pool:
        assets = list(pool.map(lookup, requests))
    table = Table("Tool", "Release", "Architecture", "Source", header_style="bold cyan")
    for asset in assets:
        if isinstance(asset, GrmlBuild):
            source = "Local Docker build"
        else:
            source = asset.url if asset.version == "local" else asset.url.split("/")[2]
        table.add_row(TITLES.get(asset.key, "Ventoy"), asset.version, asset.arch, source)
    console.print(table)
    return assets


def manual_link(asset):
    console.print(f"Get the English (United States) {asset.arch} link at {asset.url}")
    link = ask(q.password("Paste the temporary Microsoft download URL")).strip()
    if not link.startswith("https://"):
        raise ValueError("Expected an HTTPS link")
    return link


# Content-Length for the English US Windows 11 ISOs, keyed by Microsoft SHA-256.
# New downloads get a fresh HEAD check once their temporary links are available.
WINDOWS_BYTES = {
    "bd4307df32bc8af33b39ccecb1174aeb345386630f89a2b86c7a4e36b55ea650": 9_047_330_816,
    "8992f2d2cfd2fa647e579e9eb31fc21f34da8333c29b6170fde17d2ed6623e9c": 8_528_523_264,
}


def check_space(cache, sizes, builds, estimated=False):
    # Both compressed live images currently fit in about 0.8 GiB each.
    # Docker stores the build root separately from the ISO cache.
    required = builds * GIB
    for asset, length in sizes.items():
        partial = cache_file(asset, cache).with_suffix(".part")
        used = partial.stat().st_size if partial.is_file() else 0
        required += max(0, (length or 0) - used)
    free = shutil.disk_usage(cache).free
    label = "Estimated cache space" if estimated or builds else "Minimum cache space"
    console.print(f"{label} needed  {required / GIB:.2f} GiB. {free / GIB:.2f} GiB available.")
    if required + (256 << 20) > free:
        raise ValueError(
            "Insufficient cache space. Use --cache on another disk or select fewer tools."
        )


def preflight(assets, args):
    cache = args.cache
    links = {}
    windows = []
    builds = 0
    sizes = {}
    with ThreadPoolExecutor(4) as pool:
        pending = {}
        for asset in assets:
            if isinstance(asset, GrmlBuild):
                if args.rebuild_grml or not grml_build.cached(asset, cache):
                    builds += 1
                continue
            if asset.version == "local":
                continue
            path = cache_file(asset, cache)
            if path.is_file() and sha256(path) == asset.digest:
                continue
            if asset.key == "windows":
                windows.append(asset)
                sizes[asset] = WINDOWS_BYTES.get(asset.digest, 6 * GIB)
            else:
                links[asset] = asset.url
                pending[asset] = pool.submit(content_length, asset.url)
        sizes.update({asset: future.result() for asset, future in pending.items()})

    # Avoid launching Chromium or requesting expiring links on a full disk.
    check_space(cache, sizes, builds, any(a.digest not in WINDOWS_BYTES for a in windows))
    if builds:
        if not shutil.which("docker"):
            raise ValueError("Install Docker to build Grml or supply a local ISO with --local.")
        console.print("Grml also needs temporary space in Docker for one build at a time.")
    if (
        sys.stdin.isatty()
        and not (args.image or args.download_only)
        and not ask(q.confirm("Prepare and verify the selected images?"))
    ):
        raise KeyboardInterrupt
    for asset in windows:
        console.print(f"Requesting Windows {asset.arch} download link…")
        try:
            links[asset] = windows_link(asset.url)
        except Exception as exc:
            if not sys.stdin.isatty():
                raise
            console.print(str(exc).splitlines()[0], markup=False)
            links[asset] = manual_link(asset)
        sizes[asset] = content_length(links[asset]) or WINDOWS_BYTES.get(asset.digest)
    if windows:
        check_space(cache, sizes, builds)
    unknown = [asset.stem for asset, size in sizes.items() if size is None]
    if unknown:
        console.print("Size unavailable for " + ", ".join(unknown), style="yellow")
    return links


def stage(assets, args):
    links = preflight(assets, args)
    images = []
    for i, asset in enumerate(assets, 1):
        console.print(f"[cyan]{i}/{len(assets)}[/]  {asset.stem}")
        if isinstance(asset, GrmlBuild):
            images.append(grml_build.stage(asset, args.cache, args.rebuild_grml))
            continue
        if asset.version == "local":
            path = Path(asset.url)
        else:
            try:
                path = download(asset, args.cache, links.get(asset))
            except RuntimeError:
                if asset.key != "windows" or not sys.stdin.isatty():
                    raise
                path = download(asset, args.cache, manual_link(asset))
        if asset.key == "ventoy":
            archive = path
            continue
        if asset.key == "memtest" and asset.version != "local":
            asset = Asset(asset.key, asset.version, asset.arch, str(path), sha256(path))
        images.append((asset, path))
    return archive, images


def choose_drive(needed, storage):
    while True:
        choices = []
        for disk in disks.drives():
            mounts = ", ".join(disk.mounted) or "unmounted"
            label = f"{disk.path}   {disk.name}   {disk.size / 1e9:.1f} GB   {mounts}"
            reason = "too small" if disk.size < needed + storage + (42 << 20) else None
            choices.append(q.Choice(label, value=disk, disabled=reason))
        choices.extend([q.Choice("Rescan USB drives", "retry"), q.Choice("Cancel", "quit")])
        result = ask(q.select("Choose a USB drive to erase", choices=choices))
        if result == "quit":
            raise KeyboardInterrupt
        if result != "retry":
            return result


def write(command, extents, images):
    # Verify the bytes as they enter the writer, even if a cached file changed
    # while the user was choosing a drive. The EFI region always comes last
    # among the boot files, so a failure here leaves the MBR unpublished.
    expected = {path: asset.digest for asset, path in images}
    regions = [(offset, path.stat().st_size) for offset, path in extents]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as child:
        with child.stdin as pipe:
            pipe.write(json.dumps(regions).encode() + b"\n")
            with Progress() as progress:
                task = progress.add_task("Writing", total=sum(length for _, length in regions))
                for (_, path), (_, size) in zip(extents, regions):
                    digest = hashlib.sha256() if path in expected else None
                    with path.open("rb") as src:
                        while size:
                            data = src.read(min(size, 4 << 20))
                            if not data:
                                raise EOFError(f"{path} changed while writing")
                            if digest:
                                digest.update(data)
                            pipe.write(data)
                            size -= len(data)
                            progress.advance(task, len(data))
                    if digest and digest.hexdigest() != expected[path]:
                        raise ValueError(f"{path} changed since verification")
        if child.wait():
            raise RuntimeError("Writer failed. Check the error above before retrying.")


def install_usb(drive, extents, images, storage):
    """Confirm the exact target before requesting administrator access in Terminal."""
    token = drive.token()
    disks.selected(token)
    console.print("\n[bold cyan]Rescue USB · Install to USB[/]")
    console.print(f"{drive.name}  {drive.size / 1e9:.1f} GB  {drive.path}", markup=False)
    if drive.mounted:
        console.print("Mounted at " + ", ".join(drive.mounted), markup=False)
    console.print("[bold red]This will erase every partition and file on the selected USB.[/]")
    space = f" and {storage / 1e9:g} GB of exFAT storage" if storage else ""
    console.print(f"Install Ventoy with {len(images)} boot images{space}.")
    helper = [sys.executable, "-I", "-S", disks.__file__]
    mac = sys.platform == "darwin"
    if mac and os.geteuid():
        node = drive.path.replace("/dev/disk", "/dev/rdisk")
        console.print(
            f"After confirmation, macOS may ask [bold]authopen[/] for read/write access to {node}."
        )
        console.print("This opens the selected USB for writing. Python runs as your normal user.")
    elif os.geteuid():
        console.print(
            f"Only the disk writer needs administrator access to unmount, write and verify {drive.path}."
        )
        console.print(f"Writer  {disks.__file__}", markup=False)
    phrase = f"ERASE {drive.path}"
    if ask(q.text(f"Type {phrase} to proceed or press Ctrl+C to cancel")) != phrase:
        raise KeyboardInterrupt
    disks.selected(token)
    if not mac and os.geteuid():
        console.print(f"Rescue USB is running [bold]sudo -v[/] for {drive.path} in this terminal.")
        console.print("If prompted, enter your login password here. Typed characters stay hidden.")
        subprocess.run(["sudo", "-v"], check=True)
        helper = ["sudo", "-n", "--", *helper]
    write([*helper, token], extents, images)
    console.print(f"[green]Wrote and verified {drive.path}[/]")


def build(args):
    console.print("[bold cyan]Rescue USB[/]   Ubuntu LTS · architecture-aware rescue media")
    configure(args)
    assets = releases(args)
    if args.list:
        return
    if args.image and os.path.lexists(args.image):
        raise ValueError("Choose a new path for --image")
    cache = args.cache.expanduser().absolute()
    args.cache = cache
    cache.mkdir(mode=0o700, exist_ok=True)
    if cache.is_symlink() or cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
        raise ValueError(f"Expected private directory {cache}")
    with (cache / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        console.print(f"Cache  {cache}   {shutil.disk_usage(cache).free / GIB:.1f} GiB free")
        archive, images = stage(assets, args)
        needed = sum(path.stat().st_size for _, path in images)
        console.print(f"[green]Ready[/]   {needed / GIB:.2f} GiB of boot images")
        if args.download_only:
            return
        storage = 0 if args.no_storage else STORAGE
        if args.image:
            size = args.size_gb * 10**9
        else:
            drive = choose_drive(needed, storage)
            size = drive.size
            for mount in drive.mounted:
                sources = [cache, Path.cwd(), Path(__file__), *(p for _, p in images)]
                if any(p.resolve().is_relative_to(Path(mount).resolve()) for p in sources):
                    raise ValueError(
                        "Selected drive contains a build input. Use a different target."
                    )
        with tempfile.TemporaryDirectory(dir=cache) as scratch:
            extents = plan(size, storage, archive, images, Path(scratch))
            if args.image:
                helper = [sys.executable, "-I", "-S", disks.__file__]
                write([*helper, "--image", str(args.image), str(size)], extents, images)
                console.print(f"Created {args.image}")
                return
            install_usb(drive, extents, images, storage)


def main():
    try:
        build(options())
    except KeyboardInterrupt:
        console.print("\nCancelled.")
        sys.exit(130)
    except BlockingIOError:
        console.print("Cache busy. Another build is running.", style="red")
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - present external tool errors in the TUI
        console.print(f"Error: {exc}", markup=False, style="red")
        sys.exit(1)
