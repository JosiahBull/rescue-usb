# rescue-usb

Build a Ventoy rescue drive from macOS or Linux. The terminal UI selects tools, releases and CPU architectures, builds or downloads the images and verifies them, then asks which USB drive to erase.

## Run

Install [uv](https://docs.astral.sh/uv/) and curl. Linux also needs util-linux with `lsblk` support for `MOUNTPOINTS`. Building Grml requires Docker with Linux containers and support for the target CPU architecture. Run from the checkout as your normal user.

```sh
uv run rescue-usb
```

Use the arrow keys and Space to select tools. Press Enter to continue. In **Build options** you can change versions, choose a private cache directory, toggle storage, or request a fresh Grml build. The default cache is `/tmp/rescue-usb-<uid>`. Allow about 42 GiB for the current full selection plus temporary Docker space. The builder checks available cache space before requesting temporary Windows links. It uses sizes keyed to known Windows hashes and estimates new releases, budgets 1 GiB per uncached Grml image, then rechecks with the actual link sizes when available. A mirror without size metadata can still cause a shortfall. A separate disk can hold the cache if space is tight.

**Installing erases all partitions on the selected drive, including any existing storage volume.** Check the model, size, device path and mount points. Type the exact erase phrase to proceed. On macOS, Apple’s `authopen` requests read/write access to the selected device (e.g. `/dev/rdisk4` for `/dev/disk4`). The Python process stays unprivileged. On Linux the CLI shows the writer path, then runs `sudo -v` in the same terminal. The installer rechecks the device identity, unmounts the drive, streams files from the cache and verifies the written regions before publishing the partition table. An interrupted installation requires a rebuild.

## Images

| Tool | x86-64 | ARM64 | Default |
| --- | --- | --- | --- |
| Ubuntu Desktop and Server | Yes | Yes | Latest LTS point release |
| Windows 11 | Yes | Yes | Current English US release |
| Memtest86+ | Yes | Yes | Latest GRUB ISOs |
| Grml Rescue | Yes | Yes | Custom Debian 13 live environment |
| Hiren’s BootCD PE | Yes | — | Latest stable release |

The builder uses the latest stable Ventoy and generates separate boot menus for legacy x86 BIOS, x86-64 UEFI and ARM64 UEFI. Each menu shows the matching images. ARM64 requires compatible UEFI firmware and hardware support in the image. Apple Silicon Macs can run the builder. Their native boot picker cannot start Ventoy directly.

For automatic Windows downloads the tool opens Microsoft's public download form in headless Chrome or Chromium. Install a browser with `uv run playwright install chromium` if needed. If the form fails, paste a temporary English US link from Microsoft when prompted. Downloads use upstream SHA-256 values. Partial downloads can resume and verified files are reused. Local ISO overrides are trusted inputs and must match the selected architecture.

## Examples

```sh
# Inspect releases or download a subset without selecting a USB.
uv run rescue-usb --list
uv run rescue-usb --only server memtest --arch arm64 --download-only

# Use another cache or pin specific versions.
uv run rescue-usb --cache /mnt/archive/rescue-cache
uv run rescue-usb --pin ubuntu=26.04.1

# Use a previously built ISO.
uv run rescue-usb --only grml --arch amd64 --local grml.amd64=/path/to/custom.iso

# Create a new sparse disk image for a VM. This skips physical drive selection.
uv run rescue-usb --only memtest --image /tmp/rescue-test.img --size-gb 2 --no-storage
```

`--only` accepts `desktop server grml hirens memtest windows`. Version pins accept these keys, `ubuntu` for both editions, and `ventoy`. Older releases need published checksums and matching downloads. Use `--local TOOL.ARCH=/path/to/file.iso` for archived Windows or Hiren’s versions. The architecture keys are `amd64` and `arm64`.

## Disk layout and compression

Use a USB drive with 512-byte logical sectors and a capacity below 2 TiB. A nominal 64 GB drive accommodates the current full selection and separate storage. The builder uses the upstream Ventoy boot files in the [MBR layout](https://www.ventoy.net/en/doc_disk_layout.html). The first partition is exFAT for the ISOs, the second holds Ventoy EFI files, and the optional third partition is a 16 GB decimal exFAT volume named `STORAGE`. Both data volumes can appear in the host file manager. Use `--no-storage` to give the available space to the first partition.

Ventoy [maps ISO blocks directly](https://github.com/ventoy/Ventoy/issues/817), so stock ISOs keep their internal compression. The builder stores each selected image once on the USB. Grml uses XZ compression with 1 MiB SquashFS blocks. Its kernel and initrd live in the boot area and are excluded from the compressed root.

## Build Grml Rescue

```sh
# Build both ISOs without touching a drive.
uv run rescue-usb --only grml --download-only
# Refresh one image from the Debian repositories.
uv run rescue-usb --only grml --arch arm64 --rebuild-grml --download-only
```

The [recipe](rescue_usb/grml/) runs [grml-live](https://github.com/grml/grml-live) from a pinned Git revision. It starts from Debian packages, keeps the initramfs and boot media build steps and replaces the Grml runtime packages, startup scripts, menu and desktop configuration. Edit [packages](rescue_usb/grml/packages) to change the software. The Dockerfile pins [JosiahBull/dotfiles](https://github.com/JosiahBull/dotfiles) and the Zsh plugins. The build calls `setup_dotfiles` from `configure.sh` without running workstation provisioning or importing local credentials.

The builder runs as a non-root user in a temporary container with `SYS_ADMIN` and relaxed AppArmor, seccomp and system path restrictions for nested namespaces. It mounts no host directories or devices. Use trusted sources and a Docker environment that permits those operations. A foreign architecture needs working Linux binary emulation in Docker. Builds run sequentially and a foreign build can take considerably longer. Supply `--local grml.ARCH=/path/to/file.iso` to skip a build. The images use unsigned GRUB and require Secure Boot to be off.

Use `--pin grml=<full-commit-sha>` to try another compatible grml-live revision. The cache key includes the architecture, revision and recipe contents. Each build checks the ISO against the SHA-256 produced inside the container and saves the digest beside it for reuse. This detects corruption. There is no publisher checksum for a locally generated ISO. Use `--rebuild-grml` for Debian package updates even when the recipe is unchanged.

### Live session

The console logs in as `rescue` with Zsh and passwordless sudo. Type `startx` for GNOME 48 on Xorg. Use the console on low-memory machines or when the graphics driver cannot start GNOME. Firefox ESR is available from the dock or via `firefox`. GNOME removable media automount and screen locking are disabled for the session.

| Shortcut | Action |
| --- | --- |
| Super (Windows or Command) | GNOME Activities and app search |
| Ctrl + Super + T | Open GNOME Terminal |
| Super + Space | Search apps, commands and windows with Rofi |

Disk tools include `shred` from GNU coreutils, `nvme`, `hdparm`, `smartctl`, `ddrescue` and GParted. The build checks `shred` on a temporary file. Disk erasure is manual. [GNU documents limitations](https://gnu.org/software/coreutils/manual/coreutils.pdf#page=136) for SSD wear levelling and remapped sectors. Overwriting logical blocks cannot guarantee that every physical copy is gone.

Run offline checks with `uv run python -m unittest discover -s tests`.
