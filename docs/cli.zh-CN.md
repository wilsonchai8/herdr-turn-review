# 命令行、Python API 与构建

[English](cli.md) | 简体中文

以下命令均在插件根目录执行，需要 Python 3.11+。这些是独立解析和开发入口；在 herdr 中使用插件请先看 [安装与使用](../README.zh-CN.md)。

查看两轮对话的合成示例：

```sh
python3 -m herdr_turn_review examples/demo-rollout.jsonl
```

日志格式按文件自动识别，Claude Code 日志的用法相同：

```sh
python3 -m herdr_turn_review examples/demo-claude.jsonl
```

读取真实会话，输出轮次及代码差异：

```sh
python3 -m herdr_turn_review /path/to/rollout.jsonl
python3 -m herdr_turn_review /path/to/rollout.jsonl --summary
python3 -m herdr_turn_review /path/to/rollout.jsonl --turn YOUR_TURN_ID
python3 -m herdr_turn_review /path/to/rollout.jsonl --format json
```

`--summary` 在文本模式下隐藏输入和代码，仅显示轮次、状态及文件操作。JSON 输出保留完整解析结果，包括诊断；不要将真实会话输出当作脱敏数据。

解析器仅接受结构化 `FileChange`（Claude Code 日志则取 Edit、MultiEdit 和 Write 的结构化结果），按轮次保留文件操作顺序，使用事件 ID 去重。展示的是每轮内的操作差异，不合并为轮次前后净差异。失败或状态不明的操作进入诊断，无法确定归属的记录进入 `unassigned`。没有结构化事件的旧记录暂不支持自动恢复；可使用检查工具确认格式。

Python 中 `from herdr_turn_review import parse_session` 会自动识别日志格式并返回相同结构的结果；`parse_rollout` 和 `parse_claude` 分别只读取一种格式。也可调用 `from herdr_turn_review import parse_rollout`，返回 session、turns、unassigned 和 diagnostics。该函数和 CLI 保留完整导出行为；交互界面使用 PagedRolloutReader 分页。整个过程只读取指定日志，不读取或修改项目文件。

持续查看追加记录：

```sh
python3 -m herdr_turn_review /path/to/rollout.jsonl --watch
python3 -m herdr_turn_review /path/to/rollout.jsonl --watch --interval 0.5 --summary
python3 -m herdr_turn_review /path/to/rollout.jsonl --watch --format json
```

Ctrl+C 退出。文本模式只展示新增输入、文件操作及轮次状态变化；文件重载后会明确提示并重新展示。指定尚未出现的 `--turn` 时会继续等待该轮次。

`--watch --format json` 输出 JSONL，每行是 `type = snapshot` 的完整状态快照，包含 generation、reset、offset、pending_bytes、bytes_read、records_read 和 report。消费者应替换旧 report，不将多次快照当作新事件累加；generation 改变表示已重载文件。只有解析结果改变或文件重载才输出快照。

Python 集成方式：

```python
from herdr_turn_review import RolloutReader

reader = RolloutReader('/path/to/rollout.jsonl')
update = reader.poll()
report = update['report']
# 后续重复调用同一个 reader.poll()，只解析新增的完整行。
```

读取偏移、未完成尾行和解析状态驻留内存；重启后重新读取历史，不持久化单独的偏移。未完成尾行（含分段 UTF-8 字符）等待下次追加，完整坏行记录诊断后继续。文件暂时消失时 poll 抛出 OSError 并保留状态，CLI 会等待文件恢复。

通过文件设备/inode 变化识别替换，通过长度变短识别截断，并检查文件头和读取边界各最多 256 字节以识别常见原地覆盖。仅修改中部且长度与这两个片段均不变的覆盖暂不能识别；Codex 正常追加写入不受影响。bytes_read 只统计本轮读取的新内容或重载内容，不包含边界检查读取。

面向界面轮询时可使用 `reader.poll(changes_only=True)`：初次读取、重载或解析结果实际改变时返回独立 report 快照；空闲、未完成尾行、token_count/命令输出等无关记录或重复的相同状态均返回 report=None。无关记录仍推进读取偏移和记录计数，不复制整份历史。默认 poll 行为保持每次返回完整快照。

构建发行包及校验文件：

```sh
python3 scripts/build_release.py
```

输出到 dist/，包含插件清单、可执行入口、源码、合成示例、文档和测试；不包含开发日志、本机真实会话或运行诊断。
