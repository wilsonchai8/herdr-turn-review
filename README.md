# herdr-turn-review

English | [简体中文](README.zh-CN.md)

Review the code changes made by Codex CLI or Claude Code in each conversation turn inside herdr, without Git. Turns without code changes show the user question and final AI response.

Supports **Codex CLI and Claude Code**. The plugin interface is in English; user questions, AI responses, and code retain their original language.

The plugin reads Codex and Claude Code session JSONL files and displays only the file changes recorded in them (Codex `FileChange`; Claude Code `Edit`, `MultiEdit`, and `Write`). Changes made through shell commands or other programs are out of scope. It opens in an overlay and automatically identifies the current Codex or Claude Code session, without requiring a log path or session ID.

## Requirements

- Linux.
- Python 3.11+ with `curses`; no third-party Python dependencies.
- [herdr](https://github.com/herdrdev/herdr) 0.9.0 or later, installed and running.
- Codex CLI or Claude Code running in a herdr terminal, with readable local session logs.

## Installation

### 1. Check the Environment

Run in a regular terminal managed by herdr:

```sh
python3 --version
python3 -c "import curses, tomllib; print('Python modules OK')"
herdr --version
```

Confirm Python is 3.11+ and herdr is 0.9.0 or later.

### 2. Install from GitHub (Recommended)

Run:

```sh
herdr plugin install wilsonchai8/herdr-turn-review
```

You can also select a published version tag:

```sh
herdr plugin install wilsonchai8/herdr-turn-review --ref v0.1.0
```

Check the plugin list and confirm that `local.herdr-turn-review` is installed and enabled:

```sh
herdr plugin list --json
```

herdr manages the installation directory. No manual download, extraction, or extra plugin `--install` command is needed. The plugin does not install Codex hooks or modify Codex configuration.

### 3. Configure Session ID Display

Edit Codex's `~/.codex/config.toml`, or `$CODEX_HOME/config.toml` if `CODEX_HOME` is set. Configure the `[tui]` section:

```toml
[tui]
status_line = ["session-id"]
```

If `[tui]` already exists, edit that section instead of adding a duplicate. If `status_line` already exists, place `"session-id"` first in its array and keep the existing items. Save, exit, and re-enter Codex. Confirm that the full session ID is visible at the bottom; widen the terminal if needed. The plugin does not change this configuration automatically.

### 4. Open the Current Codex Session

1. Focus the Codex CLI terminal you want to review in herdr.
2. Ensure the full **Session ID** is visible in the status line using the configuration above. You do not need to copy it; the plugin reads it automatically when herdr does not provide a session identifier.
3. In herdr's plugin action list, choose **Codex Turn Review: Current Session Diff**. The plugin name is **Codex Turn Review**, its ID is `local.herdr-turn-review`, and the action ID is `open`.
4. The overlay displays the current session's history and follows new content. Press `q` to close it and return to Codex.

You can assign a shortcut to this action in herdr. The plugin does not preset or overwrite shortcuts. Normal use requires neither manual splits nor JSONL paths.

**Claude Code**: the Session ID configuration above applies to Codex only and is not needed. The plugin identifies the session from the questions and replies visible in the Claude Code terminal, and falls back to Claude Code's process registry (`~/.claude/sessions`, or `$CLAUDE_CONFIG_DIR/sessions`) when the terminal shows no matchable text. Focus the Claude Code terminal and open the same action.

### Install from Source or a Release Archive (Alternative)

Click **Code → Download ZIP** on this repository and extract it into a directory you plan to keep. Alternatively, verify and extract a release archive using the [release instructions](docs/release.md#build-and-install).

In a regular herdr terminal, enter the directory containing `herdr-plugin.toml` and run:

```sh
chmod +x bin/herdr-turn-review
./bin/herdr-turn-review --doctor
```

After the check reports `ok: true`, run:

```sh
./bin/herdr-turn-review --install
```

Successful registration reports `ok: true`, with successful `link` and `verify_link` actions. This method links the current directory as a plugin, so keep that directory. After moving it or updating the source, run `--install` again. Then configure Session ID display and open the current session as described above.

## Usage

The overlay initially loads the latest **100 turns**. In the left turn list, moving upward past the top loads **50 older turns** at a time. The complete session turn count is not calculated.

| Key | Action |
| --- | --- |
| `Tab` | Switch turn, file, and content panels |
| `↑` / `↓` | Select an item or scroll the active panel |
| `PgUp` / `PgDn` | Page up or down |
| `f` | Follow the latest turn |
| `w` | Toggle wrapping; enabled by default |
| `[` / `]` | Pan horizontally when wrapping is off |
| `e` | Open the current file in an external editor |
| `d` | Show session and editor diagnostics |
| `r` | Refresh session lookup and logs |
| `q` | Close the overlay |

For turns with code changes, the user question spans the file list and code diff columns above both. It updates when you select a turn and wraps automatically. Long questions are truncated with an ellipsis when necessary to leave room for files and diffs. Code changes appear in operation order within the turn. Turns without code changes show `Question` and `AI Response`; the AI response is rendered as Markdown (headings, lists, code blocks and inline code, emphasis, links, quotes, tables), while the question is shown verbatim. Diffs represent individual operations, not the net change between the start and end of a turn.

## Configure an External Editor

Without explicit settings, the plugin uses `VISUAL`, then `EDITOR`, then VS Code. The editor command must be available in the plugin environment.

The default configuration file is `~/.config/herdr/plugins/config/local.herdr-turn-review/config.toml`. Create it if needed; for example, to use VS Code:

```toml
[editor]
command = ["code", "--reuse-window", "--goto", "{file}:{line}"]
wait = false
```

Configuration is reread each time you press `e`. See [external editor configuration](docs/herdr-integration.md#external-editor) for terminal editors, custom config paths, and environment variables.

## Troubleshooting

**Installation fails or reports that it is outside herdr**

Run the installation command in a regular terminal managed by herdr. Confirm that the herdr command is available, its service is reachable, and the GitHub repository address is correct and accessible. For source or archive installation, run `--doctor` from the plugin root to inspect failed checks. Fix launcher permission errors with `chmod +x bin/herdr-turn-review`.

**The plugin action is missing**

Run `herdr plugin list --json` and confirm that `local.herdr-turn-review` is registered and enabled. For a GitHub installation, rerun `herdr plugin install wilsonchai8/herdr-turn-review` and follow its prompts. For a source or archive installation, ensure the directory still exists and rerun `--install` after moving or updating it.

**The overlay is empty or says “Waiting for session”**

Make sure the Codex terminal was focused before opening the action. Add `"session-id"` to `[tui].status_line` in the Codex configuration file as described above, save, and re-enter Codex. The full ID must be visible at the bottom; widen the window if needed. In the plugin, press `r` to refresh and `d` to inspect session lookup diagnostics. A newly created session without conversation content may not have any turns yet.

Logs default to `$CODEX_HOME/sessions`, or `~/.codex/sessions` when unset. If you use a custom `CODEX_HOME`, make sure the plugin launched by herdr inherits the same setting. The plugin loads only a confirmed current session; it does not guess another session by modification time.

**Preview the interface without connecting to the current session**

Run from the project root in a terminal, then press `q` to quit:

```sh
./bin/herdr-turn-review examples/demo-rollout.jsonl
```

A Claude Code example is available as `examples/demo-claude.jsonl`.

## Documentation

- [herdr integration, session detection, and legacy migration](docs/herdr-integration.md) · [简体中文](docs/herdr-integration.zh-CN.md)
- [Command line, Python API, and builds](docs/cli.md) · [简体中文](docs/cli.zh-CN.md)
- [Session format and compatibility boundaries](docs/rollout-format.md) · [简体中文](docs/rollout-format.zh-CN.md)
- [Release notes](docs/release.md) · [简体中文](docs/release.zh-CN.md)

## License

This project is licensed under the [MIT License](LICENSE).
