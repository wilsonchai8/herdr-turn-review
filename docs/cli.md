# Command Line, Python API, and Builds

English | [简体中文](cli.zh-CN.md)

Run the following commands from the plugin root with Python 3.11+. These are standalone parsing and development interfaces. To use the plugin in herdr, start with [installation and usage](../README.md).

View a synthetic example with two turns:

```sh
python3 -m herdr_turn_review examples/demo-rollout.jsonl
```

The log format is detected from the file, so Claude Code logs work the same way:

```sh
python3 -m herdr_turn_review examples/demo-claude.jsonl
```

Read a real session and export its turns and code diffs:

```sh
python3 -m herdr_turn_review /path/to/rollout.jsonl
python3 -m herdr_turn_review /path/to/rollout.jsonl --summary
python3 -m herdr_turn_review /path/to/rollout.jsonl --turn YOUR_TURN_ID
python3 -m herdr_turn_review /path/to/rollout.jsonl --format json
```

In text mode, `--summary` hides user input and code, showing only turns, status, and file operations. JSON output retains the complete parsed result, including diagnostics. Output from a real session is not anonymized.

The parser accepts only structured `FileChange` records; for Claude Code logs it uses the structured results of `Edit`, `MultiEdit`, and `Write` instead. It preserves operation order within each turn and deduplicates by event ID. Diffs describe individual operations, not the net change between the start and end of a turn. Failed operations and operations with unknown status are recorded in diagnostics; records that cannot be assigned to a turn go into `unassigned`. Older logs without structured events cannot currently be recovered automatically. Use the inspection tool to check their format.

In Python, `from herdr_turn_review import parse_session` detects the log format and returns the same result; `parse_rollout` and `parse_claude` read a single format. `from herdr_turn_review import parse_rollout` also provides a function returning `session`, `turns`, `unassigned`, and `diagnostics`. This function and the CLI export the full history; the interactive interface uses `PagedRolloutReader`. Parsing reads only the specified log, without reading or modifying project files.

Watch appended records:

```sh
python3 -m herdr_turn_review /path/to/rollout.jsonl --watch
python3 -m herdr_turn_review /path/to/rollout.jsonl --watch --interval 0.5 --summary
python3 -m herdr_turn_review /path/to/rollout.jsonl --watch --format json
```

Press Ctrl+C to stop. Text mode displays only new input, file operations, and turn status changes. A file reload is announced and its content is displayed again. If the requested `--turn` has not appeared, the watcher keeps waiting for it.

`--watch --format json` produces JSONL. Each line is a complete snapshot with `type = snapshot`, containing `generation`, `reset`, `offset`, `pending_bytes`, `bytes_read`, `records_read`, and `report`. Consumers must replace the previous report rather than accumulate snapshots as new events. A changed `generation` means the file has been reloaded. Snapshots are emitted only when parsed results change or the file is reloaded.

Python integration:

```python
from herdr_turn_review import RolloutReader

reader = RolloutReader('/path/to/rollout.jsonl')
update = reader.poll()
report = update['report']
# Keep calling reader.poll() on this instance to parse newly completed lines.
```

The read offset, incomplete trailing bytes, and parser state are held in memory. Restarting replays the history; no separate offset is persisted. Incomplete trailing lines, including split UTF-8 characters, wait for the next append. Complete malformed lines produce diagnostics without stopping subsequent parsing. If the file temporarily disappears, `poll()` raises `OSError` and retains its state; the CLI waits for recovery.

A changed device/inode identifies replacement, and a shorter file identifies truncation. The reader also checks up to 256 bytes at the file head and before the read boundary to detect common in-place rewrites. A rewrite confined to the middle, preserving length and both checked fragments, is not detected. Normal Codex appends are unaffected. `bytes_read` counts newly read or reloaded content, excluding boundary checks.

For interface polling, `reader.poll(changes_only=True)` returns an independent report snapshot on initial reading, reload, or a change to parsed results. Idle polls, incomplete trailing lines, unrelated records such as `token_count` and command output, and repeated identical state return `report=None`. Unrelated records still advance offsets and record counts without copying the full history. The default `poll()` behavior continues to return a complete snapshot every time.

Build a release archive and checksum:

```sh
python3 scripts/build_release.py
```

Output goes into `dist/` and includes the license, plugin manifest, executable launcher, source, synthetic examples, documentation, and tests. Development logs, real local sessions, and runtime diagnostics are excluded.
