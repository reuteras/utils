# Utility scripts

<img src="assets/logo.png" alt="utils icon" width="96">

This repository contains miscellaneous scripts.

## bin

Scripts in the 'bin' directory:

- claude_export.py: export Claude.ai conversations to Markdown

## Tools

### release-auditor

Tool to check for security related changes in new releases on GitHub.

More information in the project [Readme](./release-auditor/README.md).

### usbclean

Clean USB sticks. Haven't used since I had it on a Raspberry Pi that only had USB generation 2.

More information in the project [Readme](./usbclean/README.md).

## Tests

The tests cover `bin/claude_export.py` and run with [uv](https://docs.astral.sh/uv/):

```bash
uv run pytest
```
