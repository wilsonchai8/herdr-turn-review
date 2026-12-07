# 0.1.0 Release Notes

English | [简体中文](release.zh-CN.md)

## Requirements

- Linux.
- Python 3.11+ with `curses`; no third-party Python dependencies.
- herdr 0.9.0 or later, with Codex CLI running inside it.

## Features

- Review Codex file changes by conversation turn, without Git. Changes made through shell commands or other programs are excluded.
- Automatically identify the current Codex session, open it in an overlay, and follow new content.
- Load the latest 100 turns initially and 50 older turns per upward page request, without counting the entire session.
- Display the user question above both the file list and code diff when a turn contains code changes. Otherwise, display the question and final AI response.
- Support line wrapping, configurable external editors, and session diagnostics.

See the [README](../README.md) for installation, Session ID configuration, and daily use.

## Build and Install

Run from the source root:

```sh
python3 scripts/build_release.py
```

This generates:

- `dist/herdr-turn-review-0.1.0.tar.gz`
- `dist/herdr-turn-review-0.1.0.tar.gz.sha256`

The archive includes the MIT license, plugin manifest, launcher, source, documentation, synthetic examples, and tests. Development logs, runtime diagnostics, real local sessions, and personal configuration are excluded.

Place the archive and checksum file in the same directory. Verify and extract them there:

```sh
sha256sum -c herdr-turn-review-0.1.0.tar.gz.sha256
tar -xzf herdr-turn-review-0.1.0.tar.gz
cd herdr-turn-review-0.1.0
```

Register the extracted directory from a regular terminal managed by herdr:

```sh
./bin/herdr-turn-review --doctor
./bin/herdr-turn-review --install
```

After successful checks and registration, configure Session ID display as described in the [README](../README.md#3-configure-session-id-display). Focus the Codex terminal and run **Codex Turn Review: Current Session Diff**. Press `q` to close the overlay.

Keep the extracted directory after registration. If you move it or update the plugin, run `--install` again from the corresponding directory.

## Before Publishing

Run the tests from the source root:

```sh
python3 -m unittest discover -s tests -q
```

After tests pass, build the release archive and upload both the `.tar.gz` and `.sha256` files to the matching GitHub Release.
