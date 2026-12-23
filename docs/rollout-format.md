# Phase One: Codex Session Record Format

English | [简体中文](rollout-format.zh-CN.md)

## Validation Scope

On 2026-12-01, 27 rollout JSONL files under the local `~/.codex/sessions` directory were inspected read-only. Observed `cli_version` values were 0.137.0-alpha.4, 0.138.0, 0.140.0-alpha.2, 0.142.2, 0.142.5, 0.145.0, 0.154.0, and 0.172.0.

This document records local observations, not a stable protocol guaranteed across Codex versions. The investigation did not depend on online references, and real project code or user input was not copied into test fixtures.

## Files and Sessions

Observed paths follow `sessions/YYYY/MM/DD/rollout-<timestamp>-<session-id>.jsonl`. Each line is a JSON object, typically with top-level `timestamp`, `type`, and `payload`. Use session rollout files, not `history.jsonl`, which contains input history only.

`session_meta.payload` provides `id`, `cwd`, and `cli_version`. `turn_context.payload` supplies per-turn context such as `turn_id` and `cwd`. Use paths carried by the event. Resolve relative paths against the owning turn's working directory, not the plugin's launch directory. If `cwd` is missing, preserve the original path and mark it unresolved.

## Turns and Input

| Top-level type | payload.type | Purpose |
| --- | --- | --- |
| event_msg | task_started | Start a turn and read turn_id |
| turn_context | None | Supply turn_id and cwd without creating a duplicate turn |
| event_msg | task_complete | Complete a turn identified by turn_id |
| event_msg | turn_aborted | Interrupt a turn while preserving confirmed file changes |
| event_msg | item_completed | Distinguish input, file changes, and other events by item.type |

`item_completed` carries `thread_id` and `turn_id`. `item.type = UserMessage` can supply turn input; do not count a duplicate `response_item/message` for the same input as a new turn.

The sample contained 422 `task_started`, 421 `turn_context`, 389 `task_complete`, and 31 `turn_aborted` records. Records need not appear in matching sets, so counts cannot determine ownership. Prefer explicit `turn_id`; use an unambiguous active-turn context only when it is absent. Otherwise retain the record as unassigned. A turn without an ending event must not be marked complete.

## Preferred Source: Structured FileChange

Filter for top-level `type = event_msg`, `payload.type = item_completed`, and `payload.item.type = FileChange`.

Anonymized example:

```json
{
  "type": "event_msg",
  "payload": {
    "type": "item_completed",
    "thread_id": "session-example",
    "turn_id": "turn-example",
    "item": {
      "type": "FileChange",
      "id": "call-example",
      "status": "completed",
      "changes": {
        "/example/main.py": {
          "type": "update",
          "unified_diff": "@@ -1 +1 @@\n-old\n+new\n",
          "move_path": null
        }
      },
      "stdout": "Success. Updated the following files:\nM /example/main.py\n"
    }
  }
}
```

There were 413 observed `FileChange` records, all with `status = completed`, nonempty `changes`, success output in stdout, and no nonempty stderr. They contained 630 file operations:

| Type in changes | Count | Content fields |
| --- | ---: | --- |
| add | 102 | content: added file content |
| update | 525 | unified_diff: changed hunks; move_path: empty in all samples |
| delete | 3 | content: deleted file content |

`changes` maps paths to operation objects. One event can change multiple files, and one turn can have multiple events. Preserve operation order by source line. The proposed deduplication key is `(session_id, turn_id, item.id)`. If `item.id` is absent, use the source file and record position, not the file path alone.

Only confirmed successful events contribute to displayed changes. Unknown, failed, or missing statuses produce diagnostics and are excluded from successful diffs. No failed `FileChange` was observed in this sample, so other status names and partial execution behavior still need validation. A failed call must not be assumed to have had no side effects.

## Raw Tool Records and Wrappers

The sample also contained 247 direct `response_item/custom_tool_call` records with `name = apply_patch` and patch text in `input`. Matching `custom_tool_call_output` by `call_id` found 243 outputs with success markers and four verification failures. A call object's `status = completed` does not establish that execution succeeded.

Another 180 `exec` input texts contained `apply_patch`, including wrapper operations using `tools.apply_patch(...)`. This is a text-match count, not a count of successful modifications. Wrapper output may contain only `{}` and is insufficient to reconstruct a diff. Never execute JavaScript found in a log.

Structured `FileChange` covered both direct and wrapped operations in the sample; wrapped operations can have an `item.id` such as `exec-...`. Phase two therefore implements the `FileChange` path first. Raw calls serve only compatibility diagnostics and are not counted alongside `FileChange`. Logs without `FileChange` are treated as unsupported for complete parsing; their contents are neither guessed nor executed.

Ignore command operations such as `CommandExecution`, `exec_command`, and `write_stdin`. Do not parse file changes inside shell commands or inspect disk to confirm their results.

## Diff Capabilities and Phase Two Design

Updates already carry `unified_diff` for direct display. Additions and deletions carry `content`, from which one-sided diffs can be generated. Neither current file reads nor Git are needed.

Retain individual operations within each turn, grouped by file and shown chronologically. Multiple operation diffs cannot simply be concatenated into a net before/after turn diff: records may lack complete original file content, and external edits such as shell operations are out of scope. The first version explicitly shows the sequence of Codex operations, without promising full-file reconstruction or net-diff merging.

The `move_path` field was observed, but no real nonempty move was found in the sample, so rename behavior was not considered validated. Synthetic tests would cover boundaries before real samples became available.

The phase two proposed model was: Session (id/cwd/version), Turn (id/status/input), FileChangeEvent (itemId/turnId/sourceLine/status), and FileOperation (path/type/content/unifiedDiff/movePath). Retain source positions for tracing, and skip/count unknown types.

## Reading Constraints

Incremental reading was planned for phase three: retain byte offsets, wait for incomplete trailing lines, record positions of complete malformed lines while continuing, and handle truncation and replacement. The initial inspection script is a one-time scanner, not an incremental parser.

The inspection script reads lines and skips a trailing line without a newline. It counts events, versions, change-field shapes, and malformed line positions. It does not validate the complete business schema, reconstruct diffs, or produce the formal turn model.

## Phase Two Implementation Status

`herdr_turn_review.parse_rollout(path)` implements the turn model, user input, file operations, and diagnostics. The parser defines the actual field names. Operations under `events` remain in record order; `resolved_path` uses the turn's `cwd`, while the original `path` remains available.

Success currently requires `status = completed` and empty stderr. Nonempty stdout, when supplied, is checked for a success marker. A structured completed event without stdout relies on its structured status. Failed or unknown statuses and unexpected output produce diagnostics rather than successful operations. Partial-failure side effects are not recovered.

Interrupted turns retain confirmed operations. Explicit `turn_id` determines ownership, with active context as a fallback. Records without context retain their source position in `unassigned`; no turn is guessed. Missing ending events leave turns running or unknown.

One-sided add/delete diffs are implemented, including no-final-newline markers. Updates retain `unified_diff` unchanged. Nonempty `move_path` is retained and displayed, but was validated only with synthetic tests, not real move records. Incremental reading was deferred to the next phase.

## Phase Three Implementation Status

Full and incremental parsing share `RolloutParser.feed` and the same grouping rules. `RolloutReader` holds file identity, read offset, source line numbers, incomplete bytes, turn state, and event deduplication sets in memory. `poll()` feeds only newly completed lines to the parser. Its report is an independent snapshot unaffected by caller changes.

Reads are binary and limited to 64 KiB per chunk, with each poll bounded by the file size observed when opening it. Incomplete trailing lines are not decoded early, allowing split UTF-8 characters to complete. Complete malformed lines count toward source line numbers and diagnostics, without stopping later records.

Replacement, truncation, or a changed boundary fragment clears prior session state, increments `generation`, and reloads the current file. Boundary checks examine up to 256 bytes at the head and before the current read position; arbitrary in-place middle rewrites are not guaranteed to be detected. A temporarily missing log preserves state and raises `OSError` for callers to retry.

CLI `--watch` compares text output against the previous snapshot, showing only new operations and state changes. JSONL emits complete snapshots that replace prior state. Incomplete trailing lines do not produce permanent `incomplete_tail` diagnostics. Incremental state is not persisted; restarting replays history to keep offsets, grouping, and deduplication consistent.

`RolloutParser` uses an internal `revision` for visible result changes: new turns, changed status/cwd/session metadata, user input, successful file events, and new diagnostics. Internal context such as the active-turn pointer still updates normally but does not independently trigger a snapshot. Identical metadata and repeated identical status/input do not increment the revision.

`RolloutReader.poll(changes_only=True)` compares the current revision with the last published snapshot. Unrelated complete records advance offsets and counts without calling `deepcopy`. Initial reads and reloads still force a snapshot. Default `poll()` keeps returning a complete snapshot for API compatibility. Merging older pages also updates and acknowledges the published revision, avoiding another copy after a subsequent unrelated append.

## Questions and Answers Without Code Changes

Turns have an `answers` string list extracted from `AgentMessage` items in `event_msg/item_completed`. Text is accepted for `phase=final_answer`, `phase=final`, or no phase. `content` is a block array; local samples used a `text` field with `type=Text`. Commentary, reasoning, tool output, and duplicate `response_item/message` records are not final responses.

Ownership uses explicit `turn_id` or the active turn when absent; otherwise, the record is unassigned and diagnosed. Identical answer text is deduplicated without another snapshot. A new answer increments the result revision and is published normally. History boundary detection and merging preserve final answers across pages. CLI text output shows answers when there are no file events; summary mode still hides input and answer bodies.

Without successful `FileChange` events, the interface displays `inputs` and `answers`. With file events, it shows the user question above the file list and diff. Missing text has an explicit placeholder. The plugin does not execute logged commands or query external services to fill in answers.

## Pagination by Conversation Turn

The interactive interface uses `PagedRolloutReader` with `initial_turns=100` and `page_turns=50`. The first `poll()` locates the latest 100 turns by scanning backward from the tail, then parses that range forward. `load_older()` locates and merges 50 earlier turns without rebuilding loaded content. It does not count the whole file or build a full-session turn index.

Backward boundary detection deduplicates `turn_id` only for entry records: `task_started`, `turn_context`, and `EnteredReviewMode` for review turns lacking `task_started`. It prefers stopping at the boundary turn's `task_started`. Completion, interruption, answers, file changes, and `token_count` do not count toward boundaries, preventing late or duplicate old results from displacing the latest 100 turns. The first `session_meta` line is read separately for tail metadata. If fewer than a page of turns exists, reading reaches the file start. An incomplete trailing line waits for its newline before parsing.

While older history remains unloaded, results whose turn entry has not been seen do not create tail turns. Only their owner, byte position, and length are retained in memory, not their bodies or prebuilt diffs. When their turn is loaded, those records are reread at their original positions and merged with the same event-ID deduplication and diagnostic rules, preserving real late modifications, answers, and statuses. Late events for loaded turns update incrementally without reordering turns. Results outside the loaded window only advance the cursor and do not copy history snapshots. Replacement or truncation clears deferred positions.

Only loaded turns retain first-record positions for correcting merged order. There is no scan assigning global numbers to every turn. Normal records share one JSON decode between pagination filtering and business parsing; deferred records are reread and decoded only when their history is loaded.

Because absolute line counts are not scanned across the full file, paged events have `line = null` and an `offset` measured in bytes from the source file start. A fragment-relative line number is never presented as an absolute one. Ordinary `parse_rollout` and `RolloutReader` retain full reading and absolute line numbers.

Results add `history` (`has_more`, `loaded_turns`, `start_offset`, `page_turns`) and `loaded_older`. They do not return `total_turns`, `first_turn`, `last_turn`, or a global `number`. Near the file start, a final request may be needed to confirm that no older turn remains. Appends process only new tail records; replacement or truncation resets pagination.

Initial lookup scans backward only as far as needed. Unrequested older records are not decoded in advance, and there is no separate full-session counting phase. Metadata and boundary lookup can cause some extra reads, and very large individual turns require more bytes. Full exports keep their existing behavior.

Background read results use an incrementing reader revision, not Python object identity alone, to prevent address reuse from applying old results to a new source. Merging a page preserves the selected turn by ID. Full CLI exports are unaffected by pagination.

## Claude Code Session Records

Checked on 2026-12-21 against local Claude Code 2.1.353 logs and against Write and Edit results recorded on that version. This describes observed behavior, not a stable protocol.

Each line is a JSON object with `type`, `uuid`, `parentUuid`, `sessionId`, `cwd`, `version`, and `isSidechain`. There is no session header record; the session ID and working directory are read from the first records that carry them. Non-message record types such as `mode`, `file-history-snapshot`, `attachment`, and `progress` are ignored.

| type | Role |
| --- | --- |
| user | A user prompt starts a turn. Tool results are `tool_result` blocks inside `user` records and do not start a turn. |
| assistant | `message.content` holds thinking, text, and `tool_use` blocks, normally one block per record. |

A real prompt has `isMeta` and `isSidechain` unset or false and contains no `tool_result` block. Slash commands and local command output are also stored as `user` records, with text that starts with tags such as `<command-name>` or `<local-command-stdout>`; they are not turns. The turn ID is the `uuid` of the prompt record.

An assistant message without a `tool_use` block is the final response of its turn. The blocks of one message share `message.id` and are written as separate records, so text that precedes a tool call in the same message is not treated as the final response.

File changes are taken from the `toolUseResult` of a `tool_result` for `Edit`, `MultiEdit`, or `Write`:

```json
{
  "type": "user",
  "toolUseResult": {
    "filePath": "/example/main.py",
    "originalFile": "old\n",
    "structuredPatch": [
      {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-old", "+new"]}
    ],
    "userModified": false,
    "replaceAll": false
  },
  "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-example", "content": "updated"}]}
}
```

A new file is a `Write` result with `type = create` and the full `content`. Overwriting an existing file has `type = update` and carries a patch like `Edit`. A tool call is matched to its result by `tool_use_id`. Results with `is_error`, with an interruption marker, or without a usable patch are reported as diagnostics and are not shown. When `structuredPatch` is absent, the difference is computed from `originalFile` and the recorded new text. Operations are deduplicated by tool call ID within a turn.

`Bash` commands, including `apply_patch`, are not parsed. Subagent records (`isSidechain`) never start a turn.
