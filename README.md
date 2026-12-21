# rescue-usb

Build a Ventoy rescue drive from macOS or Linux.

## Run

Install [uv](https://docs.astral.sh/uv/) and curl. Linux also needs util-linux with `lsblk` support for `MOUNTPOINTS`. Building Grml requires Docker with Linux containers and support for the target CPU architecture. Run from the checkout as your normal user.

```sh
uv run rescue-usb
```
