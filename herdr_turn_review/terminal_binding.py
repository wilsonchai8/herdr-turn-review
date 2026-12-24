"""只读识别来源终端的状态栏 ID 或完整提问，不操作输入或视口。"""
import json
from pathlib import Path
import re
import unicodedata

from .history import complete_end, page_start
from .sessions import discover_sessions
from .process_binding import UUID


def plain_terminal_text(text):
    """兼容宿主残留的颜色、超链接及终端控制序列，不改变可见正文。"""
    return re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][0-2A-Z0-9]',
                  '', text).replace('\r', '')


def visible_session_id(text):
    """只识别输入框之后、画面底部的完整 UUID 状态项，忽略回答正文。"""
    lines = plain_terminal_text(text).splitlines()
    prompts = [i for i, line in enumerate(lines) if re.match(r'^\s*›(?:\s|$)', line)]
    if not prompts:
        return None
    if any(line.lstrip().startswith(('• ', '◦ ')) for line in lines[prompts[-1] + 1:]):
        return None
    footer = [(i, line.strip()) for i, line in enumerate(lines) if line.strip()]
    # Codex 会在状态栏下面再显示一行快捷键提示；不能把提示行当成状态栏。
    # 只跳过明确的提示行，不向上遍历回答正文来寻找 UUID。
    if footer and re.search(r'\?\s+(?:for\s+)?shortcuts\b|\?\s*(?:查看)?快捷键',
                            footer[-1][1], re.IGNORECASE):
        footer.pop()
    footer = footer[-1:]
    identifiers = set()
    for index, line in footer:
        if index <= prompts[-1] or line.startswith(('›', '•', '◦', '│', '```')):
            continue
        for field in line.split('·'):
            match = re.fullmatch(r'(?:(?:session(?:[ _-]*id)?|thread[ _-]*id|会话(?:\s*ID)?)\s*[:：]\s*)?('
                                 + UUID + r')', field.strip(), re.IGNORECASE)
            if match:
                identifiers.add(match.group(1).lower())
    if len(identifiers) > 1:
        raise ValueError('Source terminal footer contains multiple session IDs; cannot identify a unique session')
    return next(iter(identifiers), None)


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFC', text) if not c.isspace())


def visible_questions(text):
    """只接受完整显示的 › 提问块；底部空输入框、裁剪省略文本不作为证据。"""
    questions = []
    lines = plain_terminal_text(text).splitlines()
    for index, line in enumerate(lines):
        match = re.match(r'^\s*›\s+(.+)$', line)
        if not match:
            continue
        parts = [match.group(1)]
        boundary = index + 1
        for continuation in lines[index + 1:]:
            if not continuation.strip() or not continuation.startswith('  '):
                break
            if re.match(r'^\s*[›•◦╭╰│─]', continuation):
                break
            parts.append(continuation.strip())
            boundary += 1
        following = next((line.lstrip() for line in lines[boundary:] if line.strip()), '')
        # 底部尚未提交的输入不能用于推断会话；提问后必须已有回复/工作标记。
        if not following.startswith(('• ', '◦ ')):
            continue
        value = normalized('\n'.join(parts))
        if len(value) >= 12 and '…' not in value and '...' not in value:
            questions.append(value)
    return questions


def recent_questions(path):
    """定位尾部 100 轮，仅提取用户文本，不构建 diff 或历史快照。"""
    questions = set()
    with path.open('rb') as stream:
        metadata = json.loads(stream.readline(1024 * 1024))
        payload = metadata.get('payload', {})
        if metadata.get('type') != 'session_meta' or isinstance(payload.get('source'), dict):
            return None, questions
        identifier = payload.get('id')
        stream.seek(0, 2)
        end = complete_end(stream, stream.tell())
        start = page_start(stream, end, 100)
        stream.seek(start)
        while stream.tell() < end:
            try:
                record = json.loads(stream.readline())
                payload = record.get('payload', {})
                item = payload.get('item', {})
                if (record.get('type') != 'event_msg' or payload.get('type') != 'item_completed'
                        or not isinstance(item, dict) or item.get('type') != 'UserMessage'):
                    continue
                content = item.get('content', [])
                if isinstance(content, list):
                    text = '\n'.join(c['text'] for c in content if isinstance(c, dict) and isinstance(c.get('text'), str))
                    questions.add(normalized(text))
            except (ValueError, AttributeError, UnicodeDecodeError):
                continue
    return identifier, questions


class TerminalLocator:
    def __init__(self):
        self.cache = {}

    @staticmethod
    def read_screen(binary, pane_id):
        from .host import call
        # visible 是只读快照；不用可能滚动应用历史的 recent 来源。
        # --raw 会覆盖 --format text、强制 ANSI，不能与纯文本读取同时使用。
        result = call(binary, ['pane', 'read', pane_id, '--source', 'visible', '--format', 'text'])
        if not result['ok']:
            raise ValueError('Cannot read source terminal: ' + result['error'])
        return plain_terminal_text(result['output'])

    def recover(self, binary, pane_id, project, root, force=False, screen=None, agent='codex'):
        if screen is None:
            screen = self.read_screen(binary, pane_id)
        # Claude Code 的状态栏默认不显示会话 ID，提问也不使用 Codex 的 › 格式。
        identifier = None
        questions_of = visible_questions
        if agent != 'claude':
            identifier = visible_session_id(screen)
        if identifier:
            return {'session_id': identifier, 'path': None, 'root': Path(root)}
        if not project:
            raise ValueError('Source terminal has no project directory for log matching')
        sessions = discover_sessions(root, project)
        questions_of, tail_questions = visible_questions, recent_questions
        notes, notes_of = [], None
        if agent == 'claude':
            from .claude import claude_sessions, recent_questions as claude_recent, visible_questions as claude_visible, \
                visible_notes as claude_notes
            sessions, questions_of, tail_questions = claude_sessions(root, project), claude_visible, claude_recent
            notes_of = claude_notes
        questions = questions_of(screen)
        notes = notes_of(screen) if notes_of else []
        if not questions and not notes:
            raise ValueError('Source terminal has no sufficiently long, fully visible question '
                             + ('or reply text ' if notes_of else '') + 'for unique log matching')
        candidates = []
        live = set()
        for session in sessions:
            path = session['path'].resolve()
            live.add(path)
            try:
                stat = path.stat()
                signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                cached = self.cache.get(path)
                if force or cached is None or cached[0] != signature:
                    cached = (signature, tail_questions(path))
                    self.cache[path] = cached
                entry = cached[1]
                if notes_of:
                    # 提问必须全部出现；正文段落至少出现一个，避免未写入日志的段落或工具行造成漏配。
                    identifier, logged, written = entry
                    matched = all(q in logged for q in questions) and (not notes or any(n in written for n in notes))
                else:
                    identifier, logged = entry
                    matched = all(q in logged for q in questions)
                if isinstance(identifier, str) and identifier and matched:
                    candidates.append({'session_id': identifier, 'path': path, 'root': None})
            except (OSError, ValueError, AttributeError, UnicodeDecodeError):
                continue
        self.cache = {path: entry for path, entry in self.cache.items() if path in live}
        if len(candidates) != 1:
            raise ValueError('Terminal questions match multiple logs; cannot identify a unique session' if candidates else
                             ('Source terminal text has not matched' if notes_of else
                              'Source terminal questions have not matched') + ' the latest 100 turns of a log')
        return candidates[0]
