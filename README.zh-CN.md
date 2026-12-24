# herdr-turn-review

[English](README.md) | 简体中文

在 herdr 中查看 Codex CLI 和 Claude Code 每轮对话产生的代码差异，无需 Git。没有代码修改的轮次显示用户问题和 AI 最终回答。

支持 Codex CLI 和 Claude Code。插件界面使用英文，用户问题、AI 回答和代码内容保留原文。

插件读取 Codex 和 Claude Code 的会话 JSONL，只展示其中记录的文件修改（Codex 的 FileChange，Claude Code 的 Edit、MultiEdit 和 Write）；shell 命令或其他程序产生的变更不在范围内。默认使用悬浮窗，自动识别当前 Codex 或 Claude Code 会话，无需填写日志路径或会话 ID。

## 环境要求

- Linux。
- Python 3.11+，包含 `curses`，无需安装第三方 Python 依赖。
- 已安装并运行 [herdr](https://github.com/herdrdev/herdr)，版本 0.9.0 或以上。
- 在 herdr 终端中使用的 Codex CLI 或 Claude Code，以及可读取的本地会话日志。

## 安装

### 1. 检查环境

在 herdr 管理的普通终端中运行：

```sh
python3 --version
python3 -c "import curses, tomllib; print('Python modules OK')"
herdr --version
```

确认 Python 为 3.11+，herdr 为 0.9.0 或以上。

### 2. 从 GitHub 安装（推荐）

执行以下命令：

```sh
herdr plugin install wilsonchai8/herdr-turn-review
```

也可指定已发布的版本标签：

```sh
herdr plugin install wilsonchai8/herdr-turn-review --ref v0.1.0
```

安装后检查插件列表，确认 `local.herdr-turn-review` 已安装并启用：

```sh
herdr plugin list --json
```

herdr 会管理安装目录，无需手动下载、解压或再执行插件的 `--install`。插件不安装 Codex hook，也不修改 Codex 配置。

### 3. 配置 Session ID 显示

编辑 Codex 配置文件 `~/.codex/config.toml`；如果设置了 `CODEX_HOME`，则编辑 `$CODEX_HOME/config.toml`。在 `[tui]` 中设置：

```toml
[tui]
status_line = ["session-id"]
```

如果已有 `[tui]`，直接修改该节，不要重复添加；如果已有 `status_line` 数组，将 `"session-id"` 放在数组首位，保留其他已有项。保存后退出并重新进入 Codex，确认底部显示完整会话 ID；必要时加宽终端窗口。插件不会自动修改此配置。

### 4. 打开当前 Codex 会话

1. 回到 herdr 中要查看的 Codex CLI 终端，保持它处于焦点。
2. 按上方说明修改 Codex 配置文件，让底部状态栏显示完整 **Session ID**。无需复制这个 ID；当 herdr 未提供会话标识时，插件会自动读取它。
3. 在 herdr 的插件动作列表中选择 **Codex Turn Review: Current Session Diff**。插件名为 **Codex Turn Review**，插件 ID 为 `local.herdr-turn-review`，动作 ID 为 `open`。
4. 悬浮窗会显示当前会话的历史轮次，并持续跟随新内容。按 `q` 关闭，回到 Codex。

可以在 herdr 中为该插件动作配置快捷键；插件不预设或覆盖快捷键。正常使用无需手动创建分屏，也无需输入 JSONL 路径。

**Claude Code**：无需上面的 Session ID 配置，它只适用于 Codex。插件用 Claude Code 终端里可见的提问和回复确定会话；终端上没有可比对的文字时，退回 Claude Code 自己的进程登记（`~/.claude/sessions`，或 `$CLAUDE_CONFIG_DIR/sessions`）。聚焦 Claude Code 终端后打开同一个动作即可。

### 源码或发行包安装（备选）

在本仓库页面点击 **Code → Download ZIP**，解压到准备长期保留的目录；也可按 [发行包说明](docs/release.zh-CN.md#构建和使用) 校验并解压发行包。

在 herdr 普通终端中进入包含 `herdr-plugin.toml` 的目录，执行：

```sh
chmod +x bin/herdr-turn-review
./bin/herdr-turn-review --doctor
```

确认检查结果中的 `ok` 为 `true` 后，再执行：

```sh
./bin/herdr-turn-review --install
```

注册成功时 `ok` 为 `true`，`link` 和 `verify_link` 均成功。此方式将当前目录链接为插件，请保留该目录；移动目录或更新源码后重新运行 `--install`。之后按上方步骤配置 Session ID 并打开当前会话。

## 使用

首次加载最近 **100 轮**对话。在左侧轮次列表向上翻过顶部时，每次再加载更早的 **50 轮**。不统计完整会话总轮数。

| 按键 | 操作 |
| --- | --- |
| `Tab` | 切换轮次、文件、内容面板 |
| `↑` / `↓` | 选择条目或滚动当前面板 |
| `PgUp` / `PgDn` | 翻页 |
| `f` | 跟随最新轮次 |
| `w` | 切换自动换行，默认开启 |
| `[` / `]` | 关闭换行后横向滚动 |
| `e` | 用外部编辑器打开当前文件 |
| `d` | 查看会话定位和编辑器诊断 |
| `r` | 刷新会话定位与日志 |
| `q` | 关闭悬浮窗 |

有代码修改时，用户问题横跨文件和代码差异两栏，显示在两栏共同的上方，随选中轮次切换并自动换行；较长问题以省略号标记截断，为文件列表和差异保留空间。代码差异按轮内操作顺序展示；无代码修改时显示“Question”和“AI Response”，AI 回答按 Markdown 渲染（标题、列表、代码块与行内代码、强调、链接、引用、表格），用户问题保持原文。它展示的是各次操作的差异，不合并为整轮开始与结束之间的净差异。

## 配置外部编辑器

未配置时依次使用 `VISUAL`、`EDITOR`，最后默认使用 VS Code。编辑器命令需能在插件环境中执行。

默认配置文件为 `~/.config/herdr/plugins/config/local.herdr-turn-review/config.toml`；可自行创建该文件，例如使用 VS Code：

```toml
[editor]
command = ["code", "--reuse-window", "--goto", "{file}:{line}"]
wait = false
```

配置在每次按 `e` 时重新读取。终端编辑器、自定义配置路径及环境变量说明见 [外部编辑器配置](docs/herdr-integration.zh-CN.md#外部编辑器)。

## 常见问题

**安装失败或提示不在 herdr 环境**

在 herdr 管理的普通终端内执行安装命令，确认 herdr 命令可用、能够连接正在运行的服务，且 GitHub 仓库地址正确并可访问。源码或发行包安装时，可在插件根目录运行 `--doctor` 查看失败项；入口权限错误可执行 `chmod +x bin/herdr-turn-review` 修复。

**找不到插件动作**

运行 `herdr plugin list --json`，确认 `local.herdr-turn-review` 已注册并启用。GitHub 安装可重新执行 `herdr plugin install wilsonchai8/herdr-turn-review` 并按提示处理。源码或发行包安装需确认目录仍存在，更新或移动目录后重新执行 `--install`。

**打开后为空或显示“等待会话”**

确认打开动作前聚焦的是 Codex 终端，并按上方说明在 Codex 配置文件的 `[tui].status_line` 中加入 `"session-id"`，保存后重新进入 Codex。完整 ID 应在底部可见，必要时加宽窗口。回到插件按 `r` 刷新，按 `d` 查看会话定位原因；刚创建且尚未产生对话的会话可能暂时没有轮次。

默认从 `$CODEX_HOME/sessions` 读取日志；未设置时使用 `~/.codex/sessions`。若自定义了 `CODEX_HOME`，应让 herdr 启动的插件继承相同设置。插件仅在确认当前会话后加载，不按最近修改时间猜测其他会话。

**先查看演示，不连接当前会话**

在项目根目录的终端运行，按 `q` 退出：

```sh
./bin/herdr-turn-review examples/demo-rollout.jsonl
```

Claude Code 示例为 `examples/demo-claude.jsonl`。

## 更多说明

- [herdr 集成、会话识别与旧版迁移](docs/herdr-integration.zh-CN.md) · [English](docs/herdr-integration.md)
- [命令行导出、Python API 与构建](docs/cli.zh-CN.md) · [English](docs/cli.md)
- [会话格式与兼容边界](docs/rollout-format.zh-CN.md) · [English](docs/rollout-format.md)
- [发行说明](docs/release.zh-CN.md) · [English](docs/release.md)

## 许可证

本项目采用 [MIT License](LICENSE)。
