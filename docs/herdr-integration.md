# Review the Current Codex Session in herdr

English | [简体中文](herdr-integration.zh-CN.md)

## Normal Workflow

Follow the [README](../README.md#installation) to install from GitHub with `herdr plugin install wilsonchai8/herdr-turn-review`. Then configure Session ID display and use the plugin action. No local registration command is needed for this installation method.

For a source checkout or release archive, register the local directory once from a regular herdr terminal:

```sh
cd herdr-turn-review
./bin/herdr-turn-review --install
```

Register again after manifest changes that add actions. For a release archive, replace the `cd` path with its extracted directory.

Registration only calls `herdr plugin link`. It does not install Codex integrations or hooks, or modify Codex's `config.toml` or `hooks.json`. Opening, polling, and refreshing with `r` identify the source through read-only queries, preserving the existing Codex launch and conversation workflow.

The old active reporting entry point is disabled. Legacy plugin hook calls exit immediately without reading input or connecting to herdr. To clean up old settings explicitly, run from a regular terminal:

```sh
./bin/herdr-turn-review --remove-session-hooks
```

This removes only `session_hook.py` handlers carrying the plugin's command marker, preserving other hooks, configuration fields, and file permissions. Files are not written if there is no matching entry. Older versions also invoked herdr's native integration installer. To remove that separate integration, use `herdr integration uninstall codex`. The plugin does not automatically uninstall host integrations or disable hooks, since those may serve other tools.

Focus the Codex pane you want to review and run **Codex Turn Review: Current Session Diff** in herdr (action ID: `open`; plugin ID: `local.herdr-turn-review`). You can assign your own shortcut. The plugin opens a focused overlay showing the current session's turns, files, and diffs. Press `q` to return to Codex; no manual split is needed.

Normal use requires no log path, project directory, or session ID entry. Each open action creates a new overlay; it does not toggle or focus an existing one.

herdr opens the overlay in the active window. This placement does not accept `target-pane`, `workspace`, or `direction`. Source Codex identifiers are passed separately through environment variables, not as layout parameters.

## Automatic Session Detection

- Identify the source using `focused_pane_id` in `HERDR_PLUGIN_CONTEXT_JSON`, rather than the action process's own working directory or pane.
- Find that pane's Codex entry in `herdr agent list` and obtain its native `agent_session.value`, `terminal_id`, and `cwd`.
- If herdr provides no ID, first read the source terminal's `visible` screen and extract a complete UUID from the bottom status line after the input box. If the last line is a known shortcut hint such as `? for shortcuts`, skip it and inspect the preceding status line. Response text, drafts, and truncated UUIDs are not evidence. Unknown trailing lines are not skipped to search the response body. Multiple IDs on one line are rejected. Edit Codex's `~/.codex/config.toml` (or `$CODEX_HOME/config.toml` when set), placing `"session-id"` first in `[tui]`'s `status_line` array while preserving existing items. Do not create a duplicate `[tui]` section. Re-enter Codex after saving and ensure the full ID is visible rather than clipped by a narrow window. The plugin does not change this configuration. See the [README example](../README.md#3-configure-session-id-display).
- After detecting a status line ID, use the shared log lookup cache and validate `session_meta.id`. Do not query processes or scan project questions. If the matching log has not been written, wait for that ID rather than selecting another session. A later status line ID change switches sessions automatically; users never need to copy or enter it.
- Screen reads use only `--format text`, not `--raw`, which would override plain text mode. Remaining ANSI colors and OSC hyperlinks are stripped so control sequences cannot disrupt ID or question matching. A detected ID appears at the top even before its log exists. `No session log` indicates the locating/reading stage; `No turns yet` indicates a loaded but empty session.
- The overlay inherits the source identifiers, locates the rollout matching the native ID, and checks the first line's `session_meta.id`.
- Refresh the source in the background. Until a session log is located, retry approximately one second after each query completes; once located, check approximately every five seconds. Switching sessions in the same pane loads the new log. `terminal_id` continues to identify a pane after it moves.
- Multiple sessions in one directory are never selected by modification time. Missing identifiers or unwritten logs produce a waiting state. Once a new ID is confirmed, clear the previous content before loading it.
- If herdr temporarily stops providing an ID, obtain the source pane's PID through `process-info`. On Linux, inspect its writable rollout, held writer lock, or held session reference lock under `tui-thread-reference-capabilities`, then recover and validate the native session ID. Reference locks support READ and WRITE, including cases where the foreground process holds no writable log descriptor. Accept only a unique match, without guessing by directory or modification time. If recovery fails, retain the last confirmed history and show the reason.
- If the process cannot confirm an ID either, take a read-only `pane read visible` snapshot. Extract complete `›` question blocks that already have response or work markers, and compare them with user questions in the latest 100 turns of each session in the same project. Load a session only when all visible questions match exactly one log. Normalize Unicode NFC and whitespace, but still require complete equality. Do not use substring or fuzzy matching, or choose by modification time. Reject questions shorter than 12 non-whitespace characters, ellipsized text, and unsubmitted input. Exclude subagent session logs.
- Terminal matching reads only the current visible snapshot. It sends no keys or prompts and does not scroll. The question index extracts text without constructing diffs, and is cached by log device, inode, size, and mtime. File changes or `r` rebuild it. Each source lookup still reads the terminal screen again. Missing complete questions, duplicate matches, or unwritten logs produce a waiting state with a specific reason.
- If no read-only method confirms an ID, the plugin does not create hooks, actively report sessions, or require a Codex restart. When herdr later supplies an ID or the screen provides a unique match, the overlay loads the corresponding log automatically.

Logs default to `$CODEX_HOME/sessions`, or `~/.codex/sessions` when unset. A custom `CODEX_HOME` normally needs to be inherited by the plugin. Linux process recovery can discover a custom directory from the actual writable path or writer lock. The plugin neither reads process environment variables nor scans unrelated processes.

If the header says `Waiting for session` and the footer is waiting for a herdr session identifier, the log has not been located; this does not mean the log is empty. Recovery inspects only the source pane's foreground process descriptors and `fdinfo` in `/proc`. A log must be open for writing and have a matching `session_meta.id`; writer and TUI reference locks must actually be held by that PID. Empty historical reference files and other processes' locks are not evidence. Ambiguity, insufficient permissions, or missing evidence never cause another session to be opened. This recovery method is Linux-specific.

If the source is neither Codex nor Claude Code, the plugin asks the user to return to such a pane rather than selecting another agent. A direct pane launch without `focused_pane_id` cannot reliably identify the source; use the `open` action.

herdr queries and standalone history discovery run in the background, with one source task at a time. The interface validates returned results; results from an old source do not overwrite a newly selected source. Closing does not wait for slow queries. After initial lookup, up to 16 log paths are cached and only their first-line session IDs are revalidated. Invalid paths trigger another scan. Press `r` to force a scan, including checks for duplicate logs added after caching.

Current-session mode saves the latest lookup diagnostics per overlay process to `.runtime/session-<PID>.json` under the plugin directory. Windows do not overwrite one another; each updates its own record, and at most 32 recent process records are retained. Records include PID, diagnostic path, loaded-code fingerprint, source terminal, log root, detection stage, ID, and errors. Fingerprints describe code loaded by the running process, so an old overlay is not mislabeled as the latest file on disk. Screen diagnostics retain only anonymized shapes of trailing lines and UUIDs, not question/response text or process environment variables. Press `d` to inspect session and editor diagnostics, including log paths and loaded turn counts. These distinguish missing logs, unrecognized IDs, and failed source queries. Diagnostic write failures do not interrupt lookup; their errors remain in the trace.

When source lookup raises an exception, the background task forwards the current failure stage and diagnostics to replace an earlier successful trace. Exceptions without structured diagnostics also clear the old success state and show the new source error. Late results from an old source remain ignored.

## Claude Code Sessions

Claude Code sources follow the same read-only flow. Nothing is installed and no configuration is changed.

- herdr reports `agent = claude` for the source pane. Logs live under `$CLAUDE_CONFIG_DIR/projects` (default `~/.claude/projects`) as `<session ID>.jsonl`. A log is accepted only when the first record carrying `sessionId` matches the ID. Multiple matches are never guessed.
- Session identification, in order: the native ID when herdr's Claude Code integration provides one; otherwise the text visible on the source terminal; otherwise the process registry.
- Terminal text: a read-only snapshot of the visible pane. Submitted questions (`❯`) must all appear, and at least one reply paragraph (`●`) must appear, in the last 100 turns of exactly one log for the same project. Text typed in the input box is ignored. Only letters, digits, and ideographs are compared, so Markdown markers in the log do not prevent a match, and short questions such as those written in Chinese still count. Once a pane has been identified this way, that session is kept while the pane shows no matchable text, such as tool output only.
- Process registry: read `sessions/<PID>.json` for the pane's foreground process, or for its live descendants when the foreground process has no entry. A unique result is required. The registered session is not always the one shown in the pane; for example, the entry can name a session that was just created and has no conversation yet.
- A turn starts at each user prompt. Slash commands, local command output, task notifications, and meta messages are not turns. The final response is the text of an assistant message that makes no tool calls.
- File changes come only from successful `Edit`, `MultiEdit`, and `Write` tool results, using the `structuredPatch` recorded in the log. A new file is shown as an add. Changes made through `Bash`, including `apply_patch`, are out of scope.
- Records before the first loaded prompt belong to a turn that is not loaded yet. They are kept by position and merged when that turn's history loads.
- Verified against Claude Code 2.1.353 on Linux, including the live terminal format: `❯` questions, `●` replies, and an input box between two rules. A pane that shows only tool output cannot be identified from its content until a question or reply is visible; the status line then says so.

## Interface Controls

The interface has turn, file, and diff columns. Additions are green and deletions red; repeated operations on one file appear in order. The minimum size is 72 columns by 12 rows. The plugin uses Python 3.11+ standard-library `curses` and supports Linux. Interface labels are English; conversation and code content retain their original language.

Consecutive renames within a turn are grouped along the operation chain. The file list shows the final path while retaining each operation's original path, destination, and diff order. `e` opens the final path at the latest diff. Recreating an old path after a rename creates a separate file entry, rather than joining the original file's chain. Deleting and recreating the same path without renaming remains one group.

For a turn without successful code changes, the right side shows the question and final AI response under bold `Question` and `AI Response` headings, separated by a horizontal rule sized to the panel. The AI response is rendered as Markdown (headings, lists, code blocks and inline code, emphasis, links, quotes, rules, tables); the question is shown verbatim. For a turn with code changes, `Question` spans the file and diff columns above both; long questions wrap and are truncated with an ellipsis when needed to leave room below. Tab/Shift+Tab switches between the turn list and conversation panel when there are no changes. ↑↓/PgUp/PgDn scroll, and `w` toggles wrapping. Explicit placeholders cover pending responses, interrupted turns, and missing records. Commentary is not treated as a final response. With no files, `e` only shows a notice.

Preview a conversation without code changes using `./bin/herdr-turn-review examples/conversation-rollout.jsonl`.

Initially, locate and parse the latest 100 turns from the tail, without counting the whole file. In the turn list, move upward past the first loaded turn to load 50 older turns; PgUp can also trigger loading. The footer shows loaded counts, progress, and history boundaries, not the full session count. List numbers are relative to the loaded window. Pagination preserves the selected turn by native ID, and live appends do not force history browsing back to the latest turn.

Only explicit turn-entry records count toward page boundaries. Late answers, completion records, or file events for old turns do not displace the latest 100 turns or make following jump backward. Results for unloaded history retain only byte positions until that history is loaded and merged. Real late modifications are preserved, while duplicates use the original event ID for deduplication. Late results for already loaded turns update those turns normally.

Pagination, initial loading, and live incremental reading share one background task slot to avoid concurrent mutation of the same log state. Old reads cannot overwrite a new Codex session. If fewer than 50 older turns remain, load the remainder and stop requesting more. Loaded history stays in memory for the overlay's lifetime without repeated parsing. Reopening starts from the latest 100 turns.

A history request records the selected turn and navigation revision. If the user selects another turn during loading, keep that new selection rather than applying old page movement. Moving away and back is also detected. Pressing `f` to resume following during loading gives priority to the latest turn.

| Key | Action |
| --- | --- |
| Tab / Shift+Tab | Switch turn, file, and diff panels |
| ↑↓ or j/k | Select or scroll |
| PgUp / PgDn | Page up or down |
| w | Toggle wrapping; enabled by default |
| [ / ] | Pan the diff horizontally when wrapping is off |
| f | Toggle following the latest turn |
| e | Open the current file in an external editor |
| d | Show session and editor diagnostics; Esc/d returns |
| r | Refresh records and source immediately |
| q / Ctrl+C | Quit |

Selecting a historical turn pauses following; press `f` to resume. A changed source Codex session ID still switches sessions. Current-session mode disables `s` for choosing other logs, preserving the meaning of the current session.

Diffs wrap to the right panel's display width by default and reflow on resize. Continuation lines start with `↪` and retain their addition, deletion, or heading color. Wrapping changes only the display, not logs or code. Scrolling uses visible wrapped rows. Layouts are cached until their data or panel width changes.

Diff file headers are recognized only before the first hunk. Inside a hunk, code starting with `---` or `+++` keeps deletion/addition colors, including deleted SQL `--` comments. Editor and other operation notices expire after about five seconds, restoring pagination status; details remain available through `d`.

## External Editor

Press `e` to open the selected file at the new-file line of the latest operation's first diff hunk. This opens the current file on disk without changing historical logs. Deleted files or unresolved paths produce a notice.

Configuration is read each time `e` is pressed. Precedence is `--config`, `HERDR_TURN_REVIEW_CONFIG`, `HERDR_PLUGIN_CONFIG_DIR/config.toml`, then the default:

`~/.config/herdr/plugins/config/local.herdr-turn-review/config.toml`

If `XDG_CONFIG_HOME` is set, it replaces `~/.config` in the default path.

VS Code example:

```toml
[editor]
command = ["code", "--reuse-window", "--goto", "{file}:{line}"]
wait = false
```

For Cursor, replace `code` with `cursor`. A terminal editor example:

```toml
[editor]
command = ["nvim", "+{line}", "{file}"]
wait = true
```

`wait=true` suspends the review interface until the editor exits. `wait=false` starts it in the background while the interface remains usable. `command` is an argument array executed without a shell. It supports `{file}` and `{line}`; if `{file}` is absent, the path is appended.

Placeholders are expanded once in the original template. Inserted paths are literal and are not expanded again, preserving filenames containing `{file}` or `{line}`. Other undefined brace expressions remain unchanged.

Without `command`, the plugin uses `VISUAL`, then `EDITOR`, then VS Code. Common terminal editors wait by default; other editors start in the background. Set `wait` explicitly to override this.

Launch failures, invalid settings, and nonzero editor exits open diagnostics automatically. Press `d` anytime to inspect the latest operation. The page shows the absolute config path and whether it exists, command source (config file, VISUAL, EDITOR, or default), actual arguments, exit status, and output. ↑↓/PgUp/PgDn scroll; Esc or `d` returns without clearing the selected turn or file.

Background launchers have stdout/stderr drained continuously, retaining only the last 16 KiB to prevent blocked pipes or unbounded growth. Successful output is also available through `d`. Terminal editor stderr is forwarded through a PTY to the real terminal while retaining its tail, preserving terminal attributes and interactive output. The review interface resumes after exit. Closing the plugin does not terminate external editors.

The capture thread monitors launcher exit independently, drains for at most about 0.3 seconds afterward, then closes its read end and monitoring resources. It does not wait indefinitely for EOF from children that inherited a write end. Output arriving after that grace period is no longer captured. Closing the overlay requests capture shutdown without waiting for threads or editors, or signaling the editor.

Terminal output forwarding reopens an independent nonblocking write end; it does not set nonblocking mode on user stderr or a `dup` sharing its flags. When output is temporarily unwritable, a selector waits briefly while checking stop requests and the launcher exit deadline. Close or launcher exit releases the capture thread, selectors, and owned write end, leaving the original descriptor and blocking flags intact. If a safe independent write end cannot be opened, only error capture is retained; the original descriptor is not changed.

You can copy `examples/config.toml` as a template. The editor must be on the plugin's PATH or specified by absolute path.

## Diagnostics and Standalone Preview

```sh
./bin/herdr-turn-review --doctor
./bin/herdr-turn-review examples/demo-rollout.jsonl
```

`--doctor` reports file, version, context, and connection checks without changing configuration. The example runs in a regular terminal without a host connection.

Outside current-session mode, standalone project history browsing remains available:

```sh
./bin/herdr-turn-review --project /path/to/project --sessions-root /path/to/sessions
```

Press `s` to choose a historical session in standalone mode. An explicit JSONL path or `HERDR_TURN_REVIEW_SOURCE` overrides source detection for troubleshooting a particular log; neither is part of normal opening.

After background history-list refreshes, the highlighted record is preserved by log path, preventing modification-time sorting from selecting a different session. Only when the original record disappears is selection clamped to the remaining list. Empty lists remain usable.

## Validation Limits

herdr 0.9.0+ is required; the local binary used for validation was 0.9.5. Session field formats were checked against the local Agent Tool History `collector/herdr.ts` and `docs/POC.md`; action context was checked against reviewr's `herdr-api-notes.md`. No application code was copied from them.

Tests cover exact selection among sessions in one directory, metadata ID validation, switching, moved panes, missing IDs, wrong agents, duplicate logs, and action environment propagation. Automatic detection tests use real log structures and simulated herdr responses.

The Codex execution environment used for these checks returned `Operation not permitted` even for read-only herdr queries, preventing host-level acceptance testing there. Validate from a regular herdr terminal by registering the local plugin if needed and invoking the action from an actual Codex pane.
