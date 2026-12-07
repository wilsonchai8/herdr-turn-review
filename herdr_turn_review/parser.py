"""仅解析日志中的结构化文件操作，不读取项目文件或执行工具代码。"""
import json
import posixpath
from pathlib import Path


def _path(value, cwd):
    if posixpath.isabs(value):
        return posixpath.normpath(value)
    if isinstance(cwd, str) and posixpath.isabs(cwd):
        return posixpath.normpath(posixpath.join(cwd, value))
    return None


def _single_side_diff(path, content, kind):
    prefix = '+' if kind == 'add' else '-'
    lines = content.splitlines(keepends=True)
    count = len(lines)
    old = '/dev/null' if kind == 'add' else path
    new = path if kind == 'add' else '/dev/null'
    result = f'--- {old}\n+++ {new}\n'
    if not lines:
        return result
    result += f'@@ -0,0 +1,{count} @@\n' if kind == 'add' else f'@@ -1,{count} +0,0 @@\n'
    for line in lines:
        result += prefix + line
        if not line.endswith('\n'):
            result += '\n\\ No newline at end of file\n'
    return result


class RolloutParser:
    """在内存中保留轮次状态；feed 每次接收一条完整的 JSONL 行。"""

    def __init__(self, source):
        self.report = {'source': str(source), 'session': {'id': None, 'cwd': None, 'version': None},
                       'turns': [], 'unassigned': [], 'diagnostics': []}
        self.turns = {}
        self.active = None
        self.seen = set()
        self.source_offset = None
        self.revision = 0

    def mark_changed(self):
        """仅在可展示的解析结果改变时递增，不跟随原始日志条数递增。"""
        self.revision += 1

    def issue(self, line, kind):
        item = {'line': line, 'kind': kind}
        if self.source_offset is not None:
            item['offset'] = self.source_offset
        self.report['diagnostics'].append(item)
        self.mark_changed()

    def turn(self, identifier):
        if identifier not in self.turns:
            self.turns[identifier] = {'id': identifier, 'cwd': self.report['session']['cwd'],
                                      'status': 'unknown', 'inputs': [], 'answers': [], 'events': []}
            self.report['turns'].append(self.turns[identifier])
            self.mark_changed()
        return self.turns[identifier]

    def feed(self, line, number, offset=None):
        self.source_offset = offset
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            self.issue(number, 'invalid_json_record')
            return
        self.feed_record(record, number, offset)

    def feed_record(self, record, number, offset=None):
        """接收已解码记录，让分页过滤与业务解析共用一次 JSON 解码。"""
        self.source_offset = offset
        if not isinstance(record, dict):
            self.issue(number, 'invalid_json_record')
            return
        p = record.get('payload')
        if not isinstance(p, dict):
            return
        kind = record.get('type')
        identifier = p.get('turn_id')
        identifier = identifier if isinstance(identifier, str) and identifier else None
        if kind == 'session_meta':
            session = {'id': p.get('id'), 'cwd': p.get('cwd'), 'version': p.get('cli_version')}
            if session != self.report['session']:
                self.report['session'] = session
                self.mark_changed()
            return
        if kind == 'turn_context' and identifier:
            current = self.turn(identifier)
            cwd = p.get('cwd') or self.report['session']['cwd']
            if current['cwd'] != cwd:
                current['cwd'] = cwd
                self.mark_changed()
            self.active = identifier
            return
        if kind != 'event_msg':
            return
        subtype = p.get('type')
        if subtype == 'task_started' and identifier:
            self.active = identifier
            current = self.turn(identifier)
            if current['status'] == 'unknown':
                current['status'] = 'running'
                self.mark_changed()
            return
        if subtype in ('task_complete', 'turn_aborted') and identifier:
            current = self.turn(identifier)
            status = 'completed' if subtype == 'task_complete' else 'aborted'
            if current['status'] != status:
                current['status'] = status
                self.mark_changed()
            if self.active == identifier:
                self.active = None
            return
        item = p.get('item')
        if subtype != 'item_completed' or not isinstance(item, dict):
            return
        if item.get('type') not in ('UserMessage', 'AgentMessage', 'FileChange'):
            return
        if item.get('type') == 'AgentMessage' and item.get('phase') not in (None, 'final_answer', 'final'):
            return
        owner = identifier or self.active
        if owner is None:
            self.report['unassigned'].append({'line': number, 'item_id': item.get('id'), 'type': item.get('type')})
            self.issue(number, 'unassigned_item')
            return
        current = self.turn(owner)
        if item.get('type') in ('UserMessage', 'AgentMessage'):
            field = 'inputs' if item.get('type') == 'UserMessage' else 'answers'
            content = item.get('content', [])
            if isinstance(content, list):
                text = '\n'.join(c['text'] for c in content if isinstance(c, dict) and isinstance(c.get('text'), str))
                if text and text not in current[field]:
                    current[field].append(text)
                    self.mark_changed()
            return
        event_id = item.get('id')
        key = (owner, event_id) if isinstance(event_id, str) and event_id else (owner, offset if offset is not None else number)
        if key in self.seen:
            self.issue(number, 'duplicate_file_change')
            return
        # 未完成的事件不能阻止后续同 ID 的成功结果。
        if item.get('status') != 'completed' or item.get('stderr'):
            self.issue(number, 'unconfirmed_file_change')
            return
        stdout = item.get('stdout')
        if stdout and (not isinstance(stdout, str) or 'Success. Updated the following files:' not in stdout):
            self.issue(number, 'unconfirmed_file_change')
            return
        changes = item.get('changes')
        if not isinstance(changes, dict) or not changes:
            self.issue(number, 'invalid_changes')
            return
        operations = []
        for path, change in changes.items():
            if not isinstance(path, str) or not isinstance(change, dict):
                self.issue(number, 'invalid_operation')
                continue
            operation = change.get('type')
            field = 'unified_diff' if operation == 'update' else 'content'
            if operation not in ('add', 'update', 'delete') or not isinstance(change.get(field), str):
                self.issue(number, 'unsupported_operation')
                continue
            resolved = _path(path, current['cwd'])
            if resolved is None:
                self.issue(number, 'unresolved_path')
            move = change.get('move_path')
            if move is not None and not isinstance(move, str):
                self.issue(number, 'invalid_move_path')
                continue
            operations.append({'path': path, 'resolved_path': resolved, 'type': operation,
                               'move_path': move, 'resolved_move_path': _path(move, current['cwd']) if move else None,
                               field: change[field],
                               'diff': change[field] if operation == 'update' else _single_side_diff(path, change[field], operation)})
        if operations:
            self.seen.add(key)
            event = {'item_id': event_id, 'line': number, 'status': 'completed', 'operations': operations}
            if offset is not None:
                event['offset'] = offset
            current['events'].append(event)
            self.mark_changed()


def parse_rollout(source):
    source = Path(source)
    parser = RolloutParser(source)
    with source.open('rb') as stream:
        for number, line in enumerate(stream, 1):
            if not line.endswith(b'\n'):
                parser.issue(number, 'incomplete_tail')
                break
            parser.feed(line, number)
    return parser.report
