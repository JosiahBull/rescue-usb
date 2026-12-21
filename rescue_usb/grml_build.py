"""Build the Debian live environment inside an ephemeral Linux container."""

import hashlib
import subprocess
import tempfile
from pathlib import Path

from rich.console import Console

from .catalog import Asset
from .download import sha256

RECIPE = Path(__file__).with_name("grml")


def output_path(request, cache):
    fingerprint = hashlib.sha256(request.commit.encode())
    for path in sorted(RECIPE.iterdir()):
        if path.is_file():
            fingerprint.update(path.name.encode())
            fingerprint.update(sha256(path).encode())
    return cache / f"{request.stem}-{fingerprint.hexdigest()[:12]}.iso"


def cached(request, cache):
    path = output_path(request, cache)
    sidecar = path.with_suffix(".iso.sha256")
    if path.is_file() and sidecar.is_file() and sidecar.read_text().strip() == sha256(path):
        return path
    return None


def run_builder(container, log):
    console = Console()
    console.print(f"Grml build log  {log}", markup=False)
    with (
        log.open("w") as output,
        subprocess.Popen(
            ["docker", "start", "-a", container],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        ) as process,
    ):
        for line in process.stdout:
            output.write(line)
            if line.startswith("[") and line.rstrip().endswith("%"):
                console.print("Compressing live filesystem  " + line.rsplit(maxsplit=1)[-1].strip())
            if line.startswith(
                (
                    "I: Installing Debian",
                    "I: Installing packages for class",
                    "Rebuilding initramfs",
                    "I: Building squashfs",
                    "I: Building ISO",
                    "Mozilla Firefox",
                    "shred (GNU",
                    "E: ",
                )
            ):
                output.flush()
                console.print(line.rstrip(), markup=False)
        if process.wait():
            raise RuntimeError(f"Grml build failed. See {log}")


def build_iso(request, cache, *, apparmor="unconfined"):
    path = output_path(request, cache)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        image_id = Path(tmp) / "image.id"
        subprocess.run(
            [
                "docker",
                "build",
                "--iidfile",
                image_id,
                "--build-arg",
                f"GRML_COMMIT={request.commit}",
                RECIPE,
            ],
            check=True,
        )
        # grml-live uses nested user namespaces, mounts proc and calls pivot_root.
        # Keep all host mounts and block devices out of the build container.
        container = subprocess.check_output(
            [
                "docker",
                "create",
                "--cap-add",
                "SYS_ADMIN",
                "--security-opt",
                "systempaths=unconfined",
                "--security-opt",
                "seccomp=unconfined",
                "--security-opt",
                f"apparmor={apparmor}",
                image_id.read_text().strip(),
                request.arch,
            ],
            text=True,
        ).strip()
        try:
            run_builder(container, path.with_suffix(".log"))
            name = f"grml-rescue-{request.arch}.iso"
            source = f"{container}:/home/builder/out/grml_isos/{name}"
            for suffix in ("", ".sha256"):
                subprocess.run(["docker", "cp", source + suffix, tmp], check=True)
        finally:
            subprocess.run(["docker", "rm", "-f", container], check=False)
        iso = Path(tmp) / name
        checksum = Path(tmp) / (name + ".sha256")
        digest = sha256(iso)
        if checksum.read_text().split() != [digest, name]:
            raise ValueError("Grml ISO does not match the builder's SHA-256")
        checksum.write_text(digest + "\n")
        iso.replace(path)
        checksum.replace(path.with_suffix(".iso.sha256"))
    return path


def stage(request, cache, rebuild=False):
    path = None if rebuild else cached(request, cache)
    if path is None:
        path = build_iso(request, cache)
    digest = path.with_suffix(".iso.sha256").read_text().strip()
    return Asset(request.key, request.version, request.arch, str(path), digest), path
