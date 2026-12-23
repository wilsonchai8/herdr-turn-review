# 第一阶段：Codex 会话记录格式

[English](rollout-format.md) | 简体中文

## 验证范围

2026-12-01 只读检查本机 `~/.codex/sessions` 下 27 份 rollout JSONL。样本的 `cli_version` 为 0.137.0-alpha.4、0.138.0、0.140.0-alpha.2、0.142.2、0.142.5、0.145.0、0.154.0、0.172.0。

本文描述本地实际观测，不代表所有 Codex 版本的稳定协议。不依赖网络资料；不复制真实项目代码或用户输入作为测试数据。

## 文件与会话

样本路径形如 `sessions/YYYY/MM/DD/rollout-<timestamp>-<session-id>.jsonl`，每行是一个 JSON 对象，顶层通常包含 `timestamp`、`type`、`payload`。使用会话 rollout，不使用仅包含输入历史的 `history.jsonl`。

`session_meta.payload` 提供 `id`、`cwd`、`cli_version`。`turn_context.payload` 提供 `turn_id`、`cwd` 等轮次上下文。路径以事件自带路径为准；相对路径使用所属轮次 cwd 解析，不能使用插件启动目录。缺少 cwd 时保留原始路径并标注无法解析。

## 轮次与输入

| 顶层 type | payload.type | 作用 |
| --- | --- | --- |
| event_msg | task_started | 开始，读取 turn_id |
| turn_context | 无 | 补充 turn_id 和 cwd，不视为新的轮次 |
| event_msg | task_complete | 完成，按 turn_id 更新状态 |
| event_msg | turn_aborted | 中断，保留已完成的文件变更 |
| event_msg | item_completed | 按 item.type 区分输入、文件修改和其他事件 |

`item_completed` 本身带有 `thread_id`、`turn_id`。`item.type = UserMessage` 可提供轮次输入；不要再将同一输入的 `response_item/message` 当作新的轮次。

本次观测：422 条 task_started、421 条 turn_context、389 条 task_complete、31 条 turn_aborted。记录不一定一一配齐；不得通过计数推断归属。优先使用显式 turn_id，缺失时才考虑明确的活动轮次上下文，无法确定则保留为未归属事件。无结束事件的轮次不能标成已完成。

## 首选来源：结构化 FileChange

过滤条件：顶层 `type = event_msg`，`payload.type = item_completed`，`payload.item.type = FileChange`。

脱敏示例：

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

观测到 413 条 FileChange，全部 `status = completed`，均有非空 changes、成功 stdout、无非空 stderr。它们包含 630 个文件操作：

| changes 中的 type | 数量 | 内容字段 |
| --- | ---: | --- |
| add | 102 | content：新增文件内容 |
| update | 525 | unified_diff：修改片段；move_path：样本均为空 |
| delete | 3 | content：被删除文件内容 |

`changes` 是路径到操作对象的映射。一次事件可修改多个文件；同一轮次也可有多次事件。按源文件行号保留操作顺序，建议使用 `(session_id, turn_id, item.id)` 去重。缺少 item.id 时使用来源文件和行位置，不按路径去重。

展示成功修改时只接受已确认成功的事件；未知、失败、缺失状态保留诊断信息，不计入成功差异。当前未观察到失败 FileChange，因此其他状态名称和部分执行行为仍需样本验证，不能假设失败调用一定完全没有副作用。

## 原始工具记录与封装

样本另有 247 次直接 `response_item/custom_tool_call`，`name = apply_patch`，`input` 为补丁文本。通过 `call_id` 关联 `custom_tool_call_output`：243 次输出有成功标记，4 次是 verification failed。调用对象的 `status = completed` 不能代替执行成功判断。

还发现 180 条 `exec` 输入文本含有 apply_patch；其中有通过 `tools.apply_patch(...)` 执行的封装操作。这个数字是文本命中数，不是成功修改次数。封装输出可能只含 `{}`，不能仅依赖它恢复 diff，也不能执行日志内的 JavaScript。

结构化 FileChange 能覆盖样本中的直接和封装操作，后者的 item.id 可形如 `exec-...`。因此第二阶段先实现 FileChange 路径；原始调用仅作兼容性诊断，不与 FileChange 同时累计。没有 FileChange 的记录暂标记为不支持完整解析，不自动猜测或执行日志内容。

忽略 `CommandExecution`、`exec_command`、`write_stdin` 等命令操作；不解析 shell 内的文件修改，也不检查磁盘确认结果。

## 差异能力与第二阶段约定

update 已带 unified_diff，可直接展示操作级差异；add/delete 的 content 可生成单边差异。无需读取当前文件或使用 Git。

保留轮内各次操作，以文件分组按时间展示。多个操作的 diff 不能简单拼接为“轮次前后净差异”：修改记录不一定包含完整原始文件，且 shell 等外部编辑不在范围内。首版明确展示轮次内 Codex 操作序列，不承诺完整文件重建或净差异合并。

`move_path` 字段已观察到，但非空移动尚无真实样本；不能宣称已验证重命名。后续用合成数据覆盖边界，再补真实样本。

第二阶段建议输出模型：Session（id/cwd/version）、Turn（id/status/input）、FileChangeEvent（itemId/turnId/sourceLine/status）、FileOperation（path/type/content/unifiedDiff/movePath）。保留来源位置便于定位，未知类型跳过并计数。

## 读取约束

增量读取在第三阶段实现：保存字节偏移，未完成尾行留待追加，完整坏行记录位置并继续，避免坏行阻断后续历史。还应处理文件截断和替换。当前脚本只做一次性检查，不是增量解析器。

检查脚本按行读取并跳过无换行尾行，统计事件、版本、变更字段形状和坏行位置；它不验证完整业务 schema，不恢复 diff，也不生成正式轮次模型。

## 第二阶段实现状态

`herdr_turn_review.parse_rollout(path)` 已实现轮次模型、输入摘要来源、文件操作和诊断输出。正式字段名称以解析器为准；events 下的 operations 按记录顺序保存，resolved_path 根据轮次 cwd 解析，原始 path 保留。

当前成功判断要求 status 为 completed、stderr 为空，并在存在非空 stdout 时检查成功标记。没有 stdout 的结构化 completed 事件依赖结构化状态。失败、未知状态及异常输出只记录诊断，不进入成功操作；部分失败副作用暂不恢复。

中断轮次保留已确认的操作。按显式 turn_id 归组，缺失时使用活动上下文；无上下文的事件保留来源位置并进入 unassigned，不猜测轮次。缺少结束事件保持 running 或 unknown。

已实现 add/delete 的单边 diff（含无末尾换行标记），update 原样保留 unified_diff；非空 move_path 可保存并展示，但仅经过合成测试，仍未验证真实移动记录。增量读取仍属于下一阶段。

## 第三阶段实现状态

一次性解析与增量读取共用 RolloutParser.feed，避免两套归组规则。RolloutReader 在内存中保留文件身份、读取偏移、源行号、未完成字节、轮次状态和事件去重集合；poll 仅将新补齐的完整行交给解析器。返回的 report 为独立快照，不受调用方修改影响。

读取使用二进制模式，每次最多取 64 KiB，以轮询打开文件时的大小作为本次上限。未完成尾行无需提前解码，因此能等待分段 UTF-8 字符补全；完整坏行计入源行号与诊断，继续处理后续行。

文件替换、截断或边界片段变化时清空旧会话状态并递增 generation，重新读取当前文件。边界检测为文件头和读取位置前各最多 256 字节，不保证检测任意中部原地改写。日志暂时缺失时保留状态并抛出 OSError，调用方可以重试。

CLI --watch 的文本输出按旧快照比较，只展示新操作和状态变化；JSONL 输出整份快照，需替换旧状态。未完成尾行不会产生永久 incomplete_tail 诊断。增量状态尚未落盘；进程重启会重放历史，确保偏移与归组、去重状态一致。

RolloutParser 使用内部 revision 标识可展示结果的变化：新增轮次、状态/cwd/会话元数据改变、用户输入、成功文件事件和新诊断才递增。内部活动轮次指针等上下文仍照常更新，但不因其自身变化触发快照；相同元数据、重复相同状态/输入不递增。

RolloutReader.poll(changes_only=True) 比较当前 revision 与上次快照版本，无关完整日志只推进字节偏移和记录数，不调用 deepcopy。首次读取和文件重载仍强制返回快照。默认 poll() 继续返回完整快照，保持 API 兼容；历史分页合并后也会更新版本并确认已发布，避免下次无关追加再复制一遍。

## 无代码变更轮次的问答

Turn 新增 answers 字符串列表，从 event_msg/item_completed 的 AgentMessage 提取。接受 phase=final_answer/final 或无 phase 的文本记录；content 为块数组，本地样本使用 type=Text 的 text 字段。commentary、推理、工具输出和重复的 response_item/message 不作为最终回答。

归属使用显式 turn_id，缺失时使用当前活动轮次，无法确定时保留为未归属诊断。相同回答文本去重，不触发重复快照；新增回答递增结果版本并正常发布。历史分页边界识别和合并包含最终回答，避免跨页丢失 answers。CLI 文本输出在无文件事件时展示回答，summary 模式仍隐藏输入和回答正文。

界面无成功 FileChange 时展示 inputs 和 answers；有文件事件时在文件列表与 diff 共同上方显示用户问题。仅缺失问答文本时显示占位提示，不执行日志里的命令，也不查询外部服务补全回答。

## 按对话轮次分页

交互界面使用 PagedRolloutReader，默认 initial_turns=100、page_turns=50。poll 首次从尾部倒序定位最近 100 轮的边界，然后正向解析该范围；load_older 每次向前定位 50 轮并合入历史，不重新生成已加载的内容。不开启全文件计数或全会话轮次索引。

倒序边界定位仅通过轮次入口记录的 turn_id 去重：task_started、turn_context，以及没有 task_started 的 review 轮次使用的 EnteredReviewMode。优先在边界轮次的 task_started 处停止。完成、中断、回答、文件修改和 token_count 不参与边界计数，避免旧轮次的迟到/重复结果挤占最近 100 轮。首行 session_meta 单独读取，为尾部范围提供会话信息；不足一页时读取到文件开头。不完整尾行等待换行补齐后再解析。

仍有更早历史未加载时，未见到轮次入口的结果记录不会创建尾部轮次，只在内存保存其 owner、字节位置和长度；不会保存其完整正文或预先构建 diff。翻到对应轮次后再按原始位置读取并合并，沿用原事件 ID 去重及诊断规则，保留迟到的真实修改、回答和状态。已加载轮次的迟到事件正常增量更新，不改变轮次顺序；窗口之外的迟到结果只推进游标，不触发历史快照复制。文件替换/截断时清除延迟位置。

只为已加载轮次保留首次记录位置，用于合并后的顺序校正，不扫描所有轮次建立全局编号。正常日志行在分页筛选与业务解析间共用一次 JSON 解码；延迟记录在其所属历史加载后才重新读取和解析。

由于不扫描完整文件统计绝对行号，分页事件的 line 为 null，另带从源文件开头计算的 offset 字节位置；不会将片段内行号冒充绝对行号。普通 parse_rollout 和 RolloutReader 仍保留原有完整读取及绝对行号格式。

返回值增加 history（has_more、loaded_turns、start_offset、page_turns）和 loaded_older，不再返回 total_turns、first_turn、last_turn 或全局 number。接近文件开头时可能需要最后一次请求确认没有更早轮次。追加只处理末尾新记录；文件替换/截断后重置分页状态。

首次定位仅倒查所需范围，未请求的更早记录不提前解码；不存在单独的全会话统计阶段。元数据和边界查找可能有少量额外读取，单个轮次很大时所需字节数也会增加。普通完整导出保留原有行为。

界面后台读取结果通过递增的读取版本匹配，不能仅用 Python 对象 id 判断，以避免对象地址复用导致旧结果覆盖新来源。分页窗口合入后按轮次 ID 保持选中位置；完整 CLI 导出不受分页影响。

## Claude Code 会话记录

2026-12-21 对照本机 Claude Code 2.1.353 的日志，以及在该版本上实际记录的 Write 和 Edit 结果进行检查。本文描述实际观测，不代表稳定协议。

每行是一个 JSON 对象，包含 `type`、`uuid`、`parentUuid`、`sessionId`、`cwd`、`version` 和 `isSidechain`。日志没有会话头记录，会话 ID 和工作目录取自最先携带它们的记录。`mode`、`file-history-snapshot`、`attachment`、`progress` 等非消息记录会被忽略。

| type | 作用 |
| --- | --- |
| user | 用户提问开始一轮。工具结果是 `user` 记录中的 `tool_result` 块，不会开始新一轮。 |
| assistant | `message.content` 包含 thinking、text 和 tool_use 块，通常每条记录一个块。 |

真实提问的 `isMeta` 和 `isSidechain` 为空或 false，且不含 `tool_result` 块。斜杠命令和本地命令输出同样以 `user` 记录保存，文本以 `<command-name>`、`<local-command-stdout>` 等标签开头，它们不算轮次。轮次 ID 取提问记录的 `uuid`。

不含 `tool_use` 块的 assistant 消息是对应轮次的最终回答。同一条消息的各个块共用 `message.id` 并分行写入，因此同一条消息中位于工具调用之前的文本不作为最终回答。

文件修改取自 `Edit`、`MultiEdit` 或 `Write` 对应 `tool_result` 的 `toolUseResult`：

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

新建文件是 `type = create` 的 `Write` 结果，带完整 `content`。覆盖已有文件时 `type = update`，并像 `Edit` 一样带有补丁。工具调用通过 `tool_use_id` 与结果对应。带 `is_error`、带中断标记或没有可用补丁的结果记为诊断，不予展示。缺少 `structuredPatch` 时，由 `originalFile` 和日志中记录的新文本计算差异。同一轮次内按工具调用 ID 去重。

不解析 `Bash` 命令，包括 `apply_patch`。子代理记录（`isSidechain`）不会开始轮次。
