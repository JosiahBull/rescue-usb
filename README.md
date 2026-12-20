# rescue-usb

Build a Ventoy rescue drive from macOS or Linux. The terminal UI selects tools, releases and CPU architectures, downloads and verifies the files, then asks which USB drive to erase.

## Run

Install [uv](https://docs.astral.sh/uv/) and curl. Linux also needs util-linux with `lsblk` support for `MOUNTPOINTS`. Run from the checkout as your normal user.

```sh
uv run rescue-usb
```

Use the arrow keys and Space to select tools. Press Enter to continue. In **Build options** you can change versions, choose a private cache directory, toggle storage, or apply a SystemRescue recipe. The default cache is `/tmp/rescue-usb-<uid>`. Allow about 40 GiB for the current full selection. A separate disk can hold the cache if space is tight.

**Installing erases all partitions on the selected drive, including any existing storage volume.** Check the model, size, device path and mount points. Type the exact erase phrase to proceed. Only the disk writer needs sudo. It rechecks the device identity, unmounts the drive, streams files from the cache and verifies the written regions before publishing the partition table. An interrupted installation requires a rebuild.

## Images

| Tool | x86-64 | ARM64 | Default |
| --- | --- | --- | --- |
| Ubuntu Desktop and Server | Yes | Yes | Latest LTS point release |
| Windows 11 | Yes | Yes | Current English US release |
| Memtest86+ | Yes | Yes | Latest GRUB ISOs |
| SystemRescue, Rescuezilla and Hiren’s BootCD PE | Yes | — | Latest stable releases |

The builder uses the latest stable Ventoy and generates separate boot menus for legacy x86 BIOS, x86-64 UEFI and ARM64 UEFI. Each menu shows the matching images. ARM64 requires compatible UEFI firmware and hardware support in the image. Apple Silicon Macs can run the builder. Their native boot picker cannot start Ventoy directly.

For automatic Windows downloads the tool opens Microsoft's public download form in headless Chrome or Chromium. Install a browser with `uv run playwright install chromium` if needed. If the form fails, paste a temporary English US link from Microsoft when prompted. Downloads use upstream SHA-256 values. Partial downloads can resume and verified files are reused. Local ISO overrides are trusted inputs and must match the selected architecture.

## Examples

```sh
# Inspect releases or download a subset without selecting a USB.
uv run rescue-usb --list
uv run rescue-usb --only server memtest --arch arm64 --download-only

# Use another cache or pin specific versions.
uv run rescue-usb --cache /mnt/archive/rescue-cache
uv run rescue-usb --pin ubuntu=26.04.1 --pin systemrescue=13.03

# Use a previously built ISO.
uv run rescue-usb --only systemrescue --local systemrescue.amd64=/path/to/custom.iso

# Create a new sparse disk image for a VM. This skips physical drive selection.
uv run rescue-usb --only memtest --image /tmp/rescue-test.img --size-gb 2 --no-storage
```

`--only` accepts `desktop server systemrescue rescuezilla hirens memtest windows`. Version pins accept these keys, `ubuntu` for both editions, and `ventoy`. Older releases need published checksums and matching downloads. Use `--local TOOL.ARCH=/path/to/file.iso` for archived Windows or Hiren’s versions. The architecture keys are `amd64` and `arm64`.

## Disk layout and compression

Use a USB drive with 512-byte logical sectors and a capacity below 2 TiB. A nominal 64 GB drive accommodates the current full selection and separate storage. The builder uses the upstream Ventoy boot files in the [MBR layout](https://www.ventoy.net/en/doc_disk_layout.html). The first partition is exFAT for the ISOs, the second holds Ventoy EFI files, and the optional third partition is a 16 GB decimal exFAT volume named `STORAGE`. Both data volumes can appear in the host file manager. Use `--no-storage` to give the available space to the first partition.

Ventoy [maps ISO blocks directly](https://github.com/ventoy/Ventoy/issues/817), so stock ISOs keep their internal compression. The builder stores each selected image once on the USB. Custom SystemRescue overlays use XZ compression with 1 MiB SquashFS blocks.

## Customize SystemRescue

Install `xorriso` and, for filesystem overlays, `mksquashfs` from squashfs-tools. The builder supports the two additive directories from [SystemRescue recipes](https://www.system-rescue.org/scripts/sysrescue-customize/).

- `iso_add/` copies files into the ISO tree, including `sysrescue.d/` settings and `autorun/` scripts.
- `build_into_srm/` mirrors the live root filesystem. Files become a compressed module owned by root, enabled by `sysrescue.d/200-customize.yaml`. Set executable permissions on scripts before building.

```sh
mkdir -p recipe/build_into_srm/root
echo "Recovery notes" > recipe/build_into_srm/root/notes.txt
uv run rescue-usb --only systemrescue --recipe recipe --download-only
```

The new `custom-systemrescue.iso` appears in the cache. Omit `--download-only` to install it. Use a prebuilt ISO for recipes that need deletion or custom SquashFS arguments.

Run offline checks with `uv run python -m unittest discover -s tests`.
