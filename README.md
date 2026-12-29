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

The tests for `bin/claude_export.py` run with [uv](https://docs.astral.sh/uv/) and
those for release-auditor with [bats](https://github.com/bats-core/bats-core):

```bash
uv run pytest
bats release-auditor/tests
```
