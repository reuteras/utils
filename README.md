# Utility scripts

<img src="assets/logo.png" alt="utils icon" width="96">

This repository contains miscellaneous scripts.

## bin

Scripts in the 'bin' directory:

- claude_export.py: export Claude.ai conversations to Markdown, from the
  export `.zip` or the `conversations.json` in it

## Tools

### release-auditor

Tool to check for security related changes in new releases on GitHub.

More information in the project [Readme](./release-auditor/README.md).

### usbclean

Turns a Raspberry Pi into a station that wipes USB sticks: plug one into the chosen
port and it is overwritten, verified and formatted.

More information in the project [Readme](./usbclean/README.md).

## Tests

The tests for `bin/claude_export.py` and usbclean run with [uv](https://docs.astral.sh/uv/) and
those for release-auditor with [bats](https://github.com/bats-core/bats-core):

```bash
uv run pytest
bats release-auditor/tests
```

The tests that wipe virtual disks (loop devices on temporary files) need root,
`fdisk` and `exfatprogs`:

```bash
sudo env USBCLEAN_DISK_TESTS=1 .venv/bin/python -m pytest tests/test_usbclean_disk.py
```
