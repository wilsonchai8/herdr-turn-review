"""Claude Code 会话日志：输出与 Codex 解析相同的报告结构，界面与分页直接复用。

只读取日志中的 Edit、MultiEdit、Write 工具结果；shell 命令产生的变更不在范围内。
"""
import difflib
import json
import os
from pathlib import Path
import re
import unicodedata

from .history import PagedRolloutReader, complete_end, page_start
from .parser import RolloutParser, _path, _single_side_diff
from .reader import RolloutReader


FILE_TOOLS = ('Edit', 'MultiEdit', 'Write')
# 斜杠命令、本地命令输出和后台任务通知以用户消息形式写入日志，但不是对话轮次。
WRAPPERS = ('<command-name>', '<command-message>', '<command-args>', '<local-command-stdout>',
            '<local-command-stderr>', '<local-command-caveat>', '<bash-input>', '<bash-stdout>',
            '<bash-stderr>', '<task-notification>', '<cross-session-message>')
INTERRUPTED = '[request interrupted'


def claude_home():
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')


def claude_root():
    return claude_home() / 'projects'


def log_agent(path):
    """按文件头部判断日志来源：Codex 记录带 payload，Claude Code 记录带 sessionId/cwd。"""
    try:
        with Path(path).open('rb') as stream:
            for _ in range(64):
                line = stream.readline(4 * 1024 * 1024)
                if not line:
                    break
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get('type') == 'session_meta':
                    return 'codex'
                if isinstance(record.get('sessionId'), str) or isinstance(record.get('cwd'), str):
                    return 'claude'
    except OSError:
        pass
    return 'codex'


def user_texts(record):
    """用户消息的文本块；工具结果或结构不符时返回 None。"""
    message = record.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        texts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_result':
                return None
            if block.get('type') == 'text' and isinstance(block.get('text'), str):
                texts.append(block['text'])
        return texts
    return None


def is_interrupt(record):
    """用户中断以提问记录形式写入（“[Request interrupted by user]”），不是新轮次。"""
    if (not isinstance(record, dict) or record.get('type') != 'user'
            or record.get('isSidechain') or record.get('isMeta')):
        return False
    return any(text.lstrip().lower().startswith(INTERRUPTED) for text in user_texts(record) or [])


def prompt_text(record):
    """真实用户提问返回其文本（可能为空）；工具结果、子代理、元消息、命令包装和中断记录返回 None。"""
    if (not isinstance(record, dict) or record.get('type') != 'user'
            or record.get('isSidechain') or record.get('isMeta')):
        return None
    texts = user_texts(record)
    if texts is None:
        return None
    if any(text.lstrip().startswith(WRAPPERS) or text.lstrip().lower().startswith(INTERRUPTED) for text in texts):
        return None
    text = re.sub(r'<system-reminder>.*?</system-reminder>', '', '\n'.join(texts), flags=re.DOTALL)
    if not text.strip() and any(text.strip() for text in texts):
        return None
    return text


def is_prompt(record):
    return prompt_text(record) is not None


def claude_turn_id(record):
    value = record.get('uuid') if isinstance(record, dict) else None
    return value if isinstance(value, str) and value else None


def result_text(block):
    content = block.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(part.get('text', '') for part in content if isinstance(part, dict))
    return ''


def hunk_diff(path, hunks):
    text = f'--- {path}\n+++ {path}\n'
    for hunk in hunks:
        lines = hunk.get('lines')
        if (not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)
                or not all(isinstance(hunk.get(key), int) for key in ('oldStart', 'oldLines', 'newStart', 'newLines'))):
            return None
        text += f"@@ -{hunk['oldStart']},{hunk['oldLines']} +{hunk['newStart']},{hunk['newLines']} @@\n"
        text += ''.join(line + '\n' for line in lines)
    return text


def text_diff(path, before, after):
    return ''.join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile=path, tofile=path))


def file_operations(name, result, fallback_path, cwd):
    """由已确认的工具结果生成操作；None 表示结果不完整，[] 表示没有文本变化。"""
    path = result.get('filePath') if isinstance(result.get('filePath'), str) else fallback_path
    if not isinstance(path, str) or not path:
        return None
    resolved = _path(path, cwd)
    if resolved is None:
        resolved = path
    base = {'path': path, 'resolved_path': resolved, 'move_path': None, 'resolved_move_path': None}
    hunks = result.get('structuredPatch')
    if name == 'Write' and result.get('type') == 'create':
        content = result.get('content')
        if not isinstance(content, str):
            return None
        return [{**base, 'type': 'add', 'content': content, 'diff': _single_side_diff(path, content, 'add')}]
    if hunks is None:
        # 较早版本不附带补丁时，仅用日志中保留的修改前后文本生成差异。
        before, after = result.get('originalFile'), result.get('content')
        if name != 'Write' and isinstance(before, str) and result.get('replaceAll') is not None:
            old, new = result.get('oldString'), result.get('newString')
            if not isinstance(old, str) or not isinstance(new, str) or old not in before:
                return None
            after = before.replace(old, new) if result['replaceAll'] else before.replace(old, new, 1)
        if not isinstance(before, str) or not isinstance(after, str):
            return None
        diff = text_diff(path, before, after)
    else:
        if not isinstance(hunks, list) or not all(isinstance(hunk, dict) for hunk in hunks):
            return None
        if not hunks:
            return []
        diff = hunk_diff(path, hunks)
        if diff is None:
            return None
    if not diff:
        return []
    return [{**base, 'type': 'update', 'unified_diff': diff, 'diff': diff}]


class ClaudeParser(RolloutParser):
    """一条 user 提问开始一个轮次，其后直到下一条提问的记录都属于该轮次。"""

    def __init__(self, source):
        super().__init__(source)
        self.pending = {}
        self.confirmed = set()
        self._message = None
        self._message_id = None

    def feed_record(self, record, number, offset=None):
        self.source_offset = offset
        if not isinstance(record, dict):
            self.issue(number, 'invalid_json_record')
            return
        # 子代理的对话与工具结果（isSidechain）写在同一个日志里，不属于当前轮次。
        if record.get('isSidechain'):
            return
        self._session(record)
        message = record.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        kind = record.get('type')
        if kind == 'user':
            self._flush()
            if isinstance(content, list):
                results = [block for block in content if isinstance(block, dict) and block.get('type') == 'tool_result']
                if results:
                    for block in results:
                        self._result(block, record, number, offset)
                    return
            text = prompt_text(record)
            if text is None:
                if is_interrupt(record):
                    self._abort()
                return
            self._start(record, text, number, offset)
        elif kind == 'assistant' and isinstance(content, list):
            self._assistant(record, message, content)
        else:
            return

    def _session(self, record):
        session = self.report['session']
        changed = False
        for field, key in (('id', 'sessionId'), ('cwd', 'cwd'), ('version', 'version')):
            value = record.get(key)
            if session[field] is None and isinstance(value, str) and value:
                session[field] = value
                changed = True
        if changed:
            self.mark_changed()

    def _turn(self):
        return self.turns.get(self.active) if self.active is not None else None

    def _start(self, record, text, number, offset):
        identifier = record.get('uuid')
        if not isinstance(identifier, str) or not identifier:
            identifier = f'line-{offset if offset is not None else number}'
        current = self.turns.get(identifier)
        if current is None:
            current = self.turn(identifier)
            current['status'] = 'running'
        elif current['status'] == 'unknown':
            current['status'] = 'running'
            self.mark_changed()
        if text and text not in current['inputs']:
            current['inputs'].append(text)
            self.mark_changed()
        self.active = identifier

    def _abort(self):
        turn = self._turn()
        if turn is not None and turn['status'] == 'running':
            turn['status'] = 'aborted'
            self.mark_changed()

    def _assistant(self, record, message, content):
        identifier = message.get('id') if isinstance(message.get('id'), str) else None
        # 同一条回复的多个内容块分行写入，按消息 ID 归组后再判断是否为最终回答。
        if identifier is None or identifier != self._message_id or self._message is None:
            self._flush()
            self._message_id = identifier
            self._message = {'turn': self.active, 'texts': [], 'tools': False, 'stop': None}
        if message.get('stop_reason'):
            self._message['stop'] = message['stop_reason']
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'text' and isinstance(block.get('text'), str):
                self._message['texts'].append(block['text'])
            elif block.get('type') == 'tool_use':
                self._message['tools'] = True
                inputs = block.get('input')
                if (block.get('name') in FILE_TOOLS and isinstance(block.get('id'), str) and block['id']
                        and isinstance(inputs, dict)):
                    self.pending[block['id']] = (block['name'], inputs.get('file_path'))

    def _result(self, block, record, number, offset):
        identifier = block.get('tool_use_id')
        draft = self.pending.pop(identifier, None) if isinstance(identifier, str) else None
        if draft is None:
            return
        result_body = result_text(block).lstrip().lower()
        if result_body.startswith(INTERRUPTED) or 'interrupted by user' in result_body:
            self._abort()
            return
        if block.get('is_error'):
            self.issue(number, 'unconfirmed_file_change')
            return
        result = record.get('toolUseResult')
        if not isinstance(result, dict):
            self.issue(number, 'unconfirmed_file_change')
            return
        operations = file_operations(draft[0], result, draft[1], self.report['session']['cwd'])
        if operations is None:
            self.issue(number, 'unconfirmed_file_change')
            return
        turn = self._turn()
        if not operations:
            return
        if turn is None:
            self.report['unassigned'].append({'line': number, 'item_id': identifier, 'type': 'FileChange'})
            self.issue(number, 'unassigned_item')
            return
        if (turn['id'], identifier) in self.confirmed:
            self.issue(number, 'duplicate_file_change')
            return
        self.confirmed.add((turn['id'], identifier))
        event = {'item_id': identifier, 'line': None, 'status': 'completed', 'operations': operations}
        if offset is not None:
            event['offset'] = offset
        turn['events'].append(event)
        self.mark_changed()

    def _flush(self):
        message, self._message = self._message, None
        if message is None:
            return
        turn = self.turns.get(message['turn']) if message['turn'] is not None else None
        if turn is None:
            return
        # 只有带结束原因且不含工具调用的消息才是最终回复；生成中被中断的消息 stop 为空。
        if message['stop'] is None or message['tools']:
            return
        text = '\n'.join(part for part in message['texts'] if part.strip())
        if text and text not in turn['answers']:
            turn['answers'].append(text)
            self.mark_changed()
        if turn['status'] == 'running':
            turn['status'] = 'completed'
            self.mark_changed()

    def flush(self):
        """文件暂无新增记录时发布已经结束的最后一条回复；仍在生成中的消息留待后续记录。"""
        if self._message is not None and self._message['stop'] is None:
            return
        self._flush()


def parse_claude(source):
    source = Path(source)
    parser = ClaudeParser(source)
    with source.open('rb') as stream:
        for number, line in enumerate(stream, 1):
            if not line.endswith(b'\n'):
                parser.issue(number, 'incomplete_tail')
                break
            parser.feed(line, number)
    parser.flush()
    return parser.report


def parse_session(source):
    from .parser import parse_rollout
    return parse_claude(source) if log_agent(source) == 'claude' else parse_rollout(source)


def claude_header(path):
    """返回日志中首个带会话 ID 的记录的 (sessionId, cwd)；子代理日志返回 (None, None)。"""
    identifier = cwd = None
    try:
        with Path(path).open('rb') as stream:
            for _ in range(64):
                if identifier and cwd:
                    break
                line = stream.readline(4 * 1024 * 1024)
                if not line:
                    break
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get('isSidechain'):
                    return None, None
                if identifier is None and isinstance(record.get('sessionId'), str):
                    identifier = record['sessionId']
                if cwd is None and isinstance(record.get('cwd'), str):
                    cwd = record['cwd']
    except OSError:
        pass
    return identifier, cwd


def matches_claude_log(path, identifier):
    return claude_header(path)[0] == identifier


def claude_sessions(root, project):
    """按日志记录中的项目目录匹配会话，不依赖项目目录名的转义规则。"""
    project = Path(project).resolve()
    sessions = []
    for path in Path(root).rglob('*.jsonl'):
        try:
            identifier, cwd = claude_header(path)
            if identifier and cwd and Path(cwd).resolve() == project:
                sessions.append({'path': path, 'id': identifier, 'agent': 'claude',
                                 'mtime': path.stat().st_mtime_ns})
        except OSError:
            continue
    return sorted(sessions, key=lambda session: (-session['mtime'], str(session['path'])))


def comparable(text):
    """只保留字母、数字和汉字。终端显示的是去掉 Markdown 标记和多余空白的文本，
    与日志中的原文按字符逐一比对会因反引号、星号和标点不同而无法匹配。"""
    return ''.join(char for char in unicodedata.normalize('NFC', text) if char.isalnum())


def recent_questions(path):
    """定位尾部 100 轮，提取用户提问和 assistant 正文，返回 (会话 ID, 提问集合, 正文拼接)。

    提问被滚出画面后，画面中的 assistant 正文段落仍可用来确认来源会话。
    """
    questions = set()
    notes = []
    with path.open('rb') as stream:
        identifier, _ = claude_header(path)
        stream.seek(0, 2)
        end = complete_end(stream, stream.tell())
        start = page_start(stream, end, 100, is_prompt, claude_turn_id)
        stream.seek(start)
        while stream.tell() < end:
            try:
                record = json.loads(stream.readline())
            except (ValueError, UnicodeDecodeError):
                continue
            text = prompt_text(record)
            if text:
                questions.add(comparable(text))
            message = record.get('message') if isinstance(record, dict) and not record.get('isSidechain') else None
            content = message.get('content') if isinstance(message, dict) else None
            if record.get('type') == 'assistant' and isinstance(content, list):
                notes.extend(comparable(block['text']) for block in content
                             if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str))
    return identifier, questions, '\x00'.join(notes)


def visible_notes(text):
    """画面中 assistant 正文的段落首行；工具调用行、结果行、状态行和过短文本不作为依据。"""
    from .terminal_binding import plain_terminal_text
    notes = []
    for line in plain_terminal_text(text).splitlines():
        match = re.match(r'^\s*[●⏺]\s+(.+?)\s*$', line)
        if not match:
            continue
        value = match.group(1)
        # 工具调用显示为“名称(参数)”，例如 Read(file)。
        if re.match(r'^[\w.-]+\(', value) or '…' in value or '...' in value or len(comparable(value)) < 24:
            continue
        notes.append(comparable(value))
    return notes[:8]


RULE = re.compile(r'^\s*─{10,}(?:\s*[\w ·|:-]{1,40}\s*─{10,})?\s*$')
REPLY = ('⏺', '●', '○', '◦', '⎿')


def visible_questions(text):
    """已提交的提问显示为“❯ 提问”（早期画面为“> 提问”）；底部输入框和未提交内容不作依据。

    输入框位于两条横线之间。无法确认输入框时，最后一条提问之后必须已出现回复或工具行。
    """
    from .terminal_binding import plain_terminal_text
    lines = plain_terminal_text(text).splitlines()
    questions = []
    prompts = [index for index, line in enumerate(lines) if re.match(r'^ {0,2}(?:❯|>)\s+\S', line)]
    if not prompts:
        return questions
    last = prompts[-1]
    # 输入框的 ❯ 紧邻横线的上方或下方；输入框及其下方内容不属于已提交的对话。
    limit = len(lines)
    for rule in reversed([i for i, line in enumerate(lines) if RULE.match(line)]):
        above = next((i for i in range(max(0, rule - 3), rule) if re.match(r'^\s*❯', lines[i])), None)
        below = next((i for i in range(rule + 1, min(len(lines), rule + 4)) if re.match(r'^\s*❯', lines[i])), None)
        if below is not None:
            limit = rule
            break
        if above is not None:
            limit = above
            break
    boxed = limit < len(lines)
    for index in prompts:
        line = lines[index]
        if index >= limit:
            break
        match = re.match(r'^ {0,2}(?:❯|>)\s+(.+)$', line)
        if not match:
            continue
        if line.lstrip().startswith('>'):
            parts = [match.group(1)]
            boundary = index + 1
            for continuation in lines[index + 1:]:
                if not continuation.startswith('    '):
                    break
                parts.append(continuation.strip())
                boundary += 1
            following = next((row.lstrip() for row in lines[boundary:] if row.strip()), '')
            if not following.startswith(REPLY):
                continue
            text = '\n'.join(parts)
        else:
            # 当前画面中已提交的提问位于输入框上方；折行时首行仍是完整提问的开头。
            following = next((row.lstrip() for row in lines[index + 1:limit] if row.strip()), '')
            # 未能确认输入框位置时，最后一条提问之后必须已出现回复或工具行。
            if not following or (not boxed and index == last and not following.startswith(REPLY)):
                continue
            text = match.group(1)
        # 已提交的提问一定写在来源会话的日志里，短提问也足以确认；过短的只会造成多份命中而不被采用。
        value = comparable(text)
        if len(value) >= 4 and '…' not in text and '...' not in text:
            questions.append(value)
    return questions


def registry_session(pids, proc_root=Path('/proc'), home=None):
    """由前台进程及其在世后代的 ~/.claude/sessions/<pid>.json 登记项确定当前会话。

    交互进程可以把一个后台会话停放（parkedJobId）在自己的终端中显示，此时显示的是该后台会话。
    """
    registry = Path(home or claude_home()) / 'sessions'
    family = set(pids)
    parents = {}
    try:
        entries = list(Path(proc_root).iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if entry.name.isdigit():
            try:
                parents[int(entry.name)] = int((entry / 'stat').read_text().rsplit(')', 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
    for _ in range(16):
        grown = {pid for pid, parent in parents.items() if parent in family} | family
        if grown == family:
            break
        family = grown

    def registered(pid):
        try:
            data = json.loads((registry / f'{pid}.json').read_text())
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and isinstance(data.get('sessionId'), str) and data['sessionId'] and data.get('pid', pid) == pid:
            return data
        return None

    own = [data for pid in pids if (data := registered(pid)) is not None]
    if own:
        parked = {data['parkedJobId'] for data in own
                  if isinstance(data.get('parkedJobId'), str) and data['parkedJobId']}
        chosen = []
        if parked:
            for candidate in registry.glob('*.json'):
                if not candidate.stem.isdigit() or not (Path(proc_root) / candidate.stem).is_dir():
                    continue
                data = registered(int(candidate.stem))
                if data is not None and data.get('jobId') in parked:
                    chosen.append(data)
        chosen = chosen or own
    else:
        chosen = [registered(pid) for pid in family]
        chosen = [data for data in chosen if data is not None and data.get('kind') == 'interactive'] or \
                 [data for data in chosen if data is not None]
    identifiers = {data['sessionId'] for data in chosen}
    if not identifiers:
        raise ValueError('No registered Claude Code session found for the source pane process')
    if len(identifiers) != 1:
        raise ValueError('Source pane process references multiple Claude Code sessions; cannot identify a unique session')
    return {'session_id': identifiers.pop(), 'path': None, 'root': claude_root()}


class ClaudeLogReader(RolloutReader):
    parser_class = ClaudeParser

    def _finish(self, stream):
        self.parser.flush()


class ClaudeReader(ClaudeLogReader, PagedRolloutReader):
    """按轮次从尾部加载 Claude Code 日志。

轮内记录连续；窗口起点之前属于未加载轮次的记录只记位置，等该轮历史加载后再补入。
"""
    parser_class = ClaudeParser
    turn_start = staticmethod(is_prompt)
    turn_id = staticmethod(claude_turn_id)

    def _prepare(self, stream, info):
        end = complete_end(stream, info.st_size)
        self.history_start = page_start(stream, end, self.initial_turns, self.turn_start, self.turn_id)
        self.offset = self.history_start

    def _reset(self):
        super()._reset()
        # (字节位置, 长度)：尾部窗口和最近一页历史中，位于首个已加载提问之前的记录。
        self._leading = []
        self._page_leading = []

    def load_older(self):
        self._page_leading = []
        return super().load_older()

    def _merge_older(self, older):
        # 暂存记录紧跟在这一页之后，属于这一页最后开始的轮次。
        self._older_active = older.active
        super()._merge_older(older)

    def _replay_deferred(self, stream):
        # 上一页历史已并入，其后的尾部记录现在归属于已加载轮次；本页自身的留待下一页。
        leading, self._leading = self._leading, self._page_leading
        active, self.parser.active = self.parser.active, self._older_active
        for offset, size in leading:
            stream.seek(offset)
            raw = stream.read(size)
            if len(raw) != size:
                continue
            try:
                record = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue
            self.parser.feed_record(record, None, offset)
        self.parser.active = active
        # 补入的可能是某轮最后一条回复，立即发布，不等下一次轮询。
        self.parser.flush()

    def _feed_into(self, parser, line, offset, windowed, stream):
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            parser.feed(line, None, offset)
            return
        # 首个提问之前的记录属于尚未加载的轮次，只记录位置。
        if windowed and not parser.turns and not self.turn_start(record):
            (self._leading if parser is self.parser else self._page_leading).append((offset, len(line)))
            return
        parser.feed_record(record, None, offset)


def reader_for(path, agent=None, paged=True):
    agent = agent or log_agent(path)
    if agent == 'claude':
        return ClaudeReader(path) if paged else ClaudeLogReader(path)
    return PagedRolloutReader(path) if paged else RolloutReader(path)