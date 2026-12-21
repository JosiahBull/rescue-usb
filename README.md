# rescue-usb

Build a Ventoy rescue drive from macOS or Linux.

## Run

Install [uv](https://docs.astral.sh/uv/) and curl. Linux also needs util-linux with `lsblk` support for `MOUNTPOINTS`. Run from the checkout as your normal user.

```sh
uv run rescue-usb
```

## Grml

The installer downloads the [latest release](https://github.com/JosiahBull/rescue-usb/releases/latest) and verifies each ISO against `SHA256SUMS`. Use `--pin grml=<release-tag>` to select an older build or `--rebuild-grml` to build locally with Docker.

Changes to the Grml recipe, builder or workflow on `main` publish both amd64 and arm64 images. To refresh Debian packages, run [Grml ISOs](https://github.com/JosiahBull/rescue-usb/actions/workflows/grml.yml) manually on `main`.
