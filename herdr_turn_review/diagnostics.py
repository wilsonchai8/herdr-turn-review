"""Session diagnostics：保留状态与画面结构，不保存对话正文。"""
from datetime import datetime, timezone
import hashlib
import json
import marshal
import os
from pathlib import Path
import re
import tempfile

from .process_binding import UUID


def describe_screen(text):
    from .terminal_binding import plain_terminal_text
    lines = plain_terminal_text(text).splitlines()
    rows = []
    for index, line in list(enumerate(lines))[-10:]:
        if not line.strip():
            continue
        parts = re.split('(' + UUID + ')', line[:1000])
        shape = ''.join('<UUID>' if re.fullmatch(UUID, part) else
                        re.sub(r'[^\s›❯>│┃╭╮╰╯┌┐└┘─━═·|•◦:：?\-]+', '…', part)
                        for part in parts)
        rows.append({'row': index + 1, 'columns': len(line), 'shape': shape[:300],
                     'ids': re.findall(UUID, line[:1000])})
    return {'line_count': len(lines), 'characters': len(text), 'had_ansi': '\x1b' in text,
            'looks_like_turn_review': 'CODEX TURN REVIEW' in text,
            'prompt_rows': [i + 1 for i, line in enumerate(lines) if re.match(r'^\s*›(?:\s|$)', line)],
            'bottom_rows': rows}


def new_trace(context, root):
    from .terminal_binding import plain_terminal_text, visible_session_id
    module = Path(__file__).with_name('terminal_binding.py')
    loaded_code = marshal.dumps((plain_terminal_text.__code__, visible_session_id.__code__, UUID))
    return {'timestamp': datetime.now(timezone.utc).isoformat(), 'stage': 'agent_lookup',
            'pid': os.getpid(),
            'plugin_root': str(module.parent.parent),
            'reader_revision': hashlib.sha256(loaded_code).hexdigest()[:12],
            'source_pane': context.get('pane_id'), 'source_terminal': context.get('terminal_id'),
            'sessions_root': str(root), 'sessions_root_exists': Path(root).is_dir()}


def window_trace_path(root):
    return Path(root) / '.runtime' / f'session-{os.getpid()}.json'


def prune_traces(path):
    """仅清理本插件的进程诊断，最多保留最近更新的 32 份。"""
    if not re.fullmatch(r'session-\d+\.json', path.name):
        return
    traces = []
    for candidate in path.parent.glob('session-*.json'):
        if re.fullmatch(r'session-\d+\.json', candidate.name):
            try:
                traces.append((candidate == path, candidate.stat().st_mtime_ns, candidate))
            except OSError:
                pass
    for _, _, candidate in sorted(traces, reverse=True)[32:]:
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def write_trace(path, trace):
    if path is None:
        return
    path = Path(path)
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(trace, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(path)
        prune_traces(path)
    except OSError as error:
        trace['diagnostic_write_error'] = str(error)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
