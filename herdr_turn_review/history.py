"""按对话轮次向后读取日志，首批 100 轮，每次历史页 50 轮。"""
import json
import os

from .parser import RolloutParser
from .reader import RolloutReader


def reverse_lines(stream, end):
    """从完整行边界倒序返回 (起始字节, 结束字节, 内容)，不读取整个文件。"""
    position = end
    line_end = end
    fragments = []
    while position:
        start = max(0, position - 65536)
        stream.seek(start)
        data = stream.read(position - start)
        cursor = len(data)
        while True:
            boundary = data.rfind(b'\n', 0, cursor)
            if boundary < 0:
                fragments.append(data[:cursor])
                break
            fragments.append(data[boundary + 1:cursor])
            absolute = start + boundary + 1
            if absolute < line_end:
                yield absolute, line_end, b''.join(reversed(fragments))
            fragments = []
            line_end = absolute
            cursor = boundary
        position = start
    if line_end:
        yield 0, line_end, b''.join(reversed(fragments))


def complete_end(stream, size):
    position = size
    while position:
        start = max(0, position - 65536)
        stream.seek(start)
        block = stream.read(position - start)
        boundary = block.rfind(b'\n')
        if boundary >= 0:
            return start + boundary + 1
        position = start
    return 0


def is_turn_start(record):
    if not isinstance(record, dict) or not isinstance(record.get('payload'), dict):
        return False
    payload = record['payload']
    if record.get('type') == 'turn_context':
        return True
    if record.get('type') != 'event_msg':
        return False
    item = payload.get('item')
    return (payload.get('type') == 'task_started'
            or payload.get('type') == 'item_completed' and isinstance(item, dict)
            and item.get('type') == 'EnteredReviewMode')


def codex_turn_id(record):
    payload = record.get('payload') if isinstance(record, dict) else None
    value = payload.get('turn_id') if isinstance(payload, dict) else None
    return value if isinstance(value, str) and value else None


def page_start(stream, end, count, turn_start=None, turn_id=None):
    seen = set()
    turn_start = turn_start or is_turn_start
    turn_id = turn_id or codex_turn_id
    oldest = None
    for start, line_end, raw in reverse_lines(stream, end):
        try:
            record = json.loads(raw)
            kind = record.get('type')
            payload = record.get('payload', {})
            identifier = turn_id(record)
        except (ValueError, AttributeError, UnicodeDecodeError):
            continue
        if not identifier:
            continue
        # 轮次的迟到完成、回答或文件事件不代表新的一轮。
        if not turn_start(record):
            continue
        if identifier not in seen:
            seen.add(identifier)
            oldest = identifier
        if len(seen) > count:
            return line_end
        if len(seen) == count and identifier == oldest and kind == 'event_msg' and payload.get('type') == 'task_started':
            return start
    return 0


class PagedRolloutReader(RolloutReader):
    # 轮次入口由日志格式决定；分页边界与延迟记录共用同一判定。
    turn_start = staticmethod(is_turn_start)
    turn_id = staticmethod(codex_turn_id)

    def __init__(self, source, initial_turns=100, page_turns=50):
        if initial_turns < 1 or page_turns < 1:
            raise ValueError('Page turn counts must be greater than zero')
        self.initial_turns = initial_turns
        self.page_turns = page_turns
        super().__init__(source)

    def _reset(self):
        super()._reset()
        self.history_start = 0
        self._deferred = {}
        self._turn_offsets = {}
        self._order_dirty = False
        self._anchored = set()

    def _prepare(self, stream, info):
        end = complete_end(stream, info.st_size)
        self.history_start = page_start(stream, end, self.initial_turns, self.turn_start, self.turn_id)
        self.offset = self.history_start
        if self.history_start:
            stream.seek(0)
            first = stream.readline()
            try:
                record = json.loads(first)
                if record.get('type') == 'session_meta':
                    self.parser.feed(first, 1)
            except (ValueError, AttributeError, UnicodeDecodeError):
                pass

    def _feed(self, line, number, offset, stream=None):
        # 初始跳过的记录不做全文件行数扫描，使用稳定字节位置追溯来源。
        self._feed_into(self.parser, line, offset, self.history_start > 0, stream)

    def _feed_into(self, parser, line, offset, windowed, stream):
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            parser.feed(line, None, offset)
            return
        payload = record.get('payload') if isinstance(record, dict) else None
        owner = payload.get('turn_id') if isinstance(payload, dict) else None
        owner = owner if isinstance(owner, str) and owner else None
        if owner and self.turn_start(record):
            self._anchored.add(owner)
        if (windowed and owner and owner not in parser.turns and owner not in self._anchored
                and record.get('type') == 'event_msg'):
            subtype = payload.get('type')
            item = payload.get('item')
            completed_item = (subtype == 'item_completed' and isinstance(item, dict)
                              and item.get('type') in ('UserMessage', 'AgentMessage', 'FileChange'))
            if completed_item and item.get('type') == 'AgentMessage' and item.get('phase') not in (None, 'final_answer', 'final'):
                completed_item = False
            if subtype in ('task_complete', 'turn_aborted') or completed_item:
                # 只保留来源位置；不创建未知旧轮次或提前详细解析其 diff。
                self._deferred.setdefault(owner, {})[offset] = len(line)
                return
        if stream is not None and owner and owner not in parser.turns:
            earlier = sorted((position, size) for position, size in self._deferred.get(owner, {}).items()
                             if position < offset)
            if earlier:
                resume = stream.tell()
                try:
                    for position, size in earlier:
                        self._apply_deferred(parser, stream, position, size, owner)
                finally:
                    stream.seek(resume)
        parser.feed_record(record, None, offset)
        if owner in parser.turns:
            self._turn_offsets[owner] = min(offset, self._turn_offsets.get(owner, offset))
            pending = self._deferred.get(owner)
            if pending is not None:
                pending.pop(offset, None)
                if not pending:
                    self._deferred.pop(owner)

    def _finish(self, stream):
        self._replay_deferred(stream)

    def _apply_deferred(self, parser, stream, offset, size, owner):
        stream.seek(offset)
        raw = stream.read(size)
        if len(raw) != size:
            return
        try:
            record = json.loads(raw)
            if record.get('type') != 'event_msg' or record.get('payload', {}).get('turn_id') != owner:
                return
        except (ValueError, AttributeError, UnicodeDecodeError):
            return
        parser.feed_record(record, None, offset)
        if owner in parser.turns:
            self._turn_offsets[owner] = min(offset, self._turn_offsets.get(owner, offset))
        self._deferred[owner].pop(offset)
        if not self._deferred[owner]:
            self._deferred.pop(owner)
        self._order_dirty = True

    def _replay_deferred(self, stream):
        pending = sorted((offset, size, owner)
                         for owner, records in self._deferred.items()
                         if owner in self.parser.turns or not self.history_start
                         for offset, size in records.items())
        for offset, size, owner in pending:
            # 对应轮次已经加载，或者历史已全部加载，可按原始字节顺序合并。
            self._apply_deferred(self.parser, stream, offset, size, owner)
        if self._order_dirty:
            before = [turn['id'] for turn in self.parser.report['turns']]
            self.parser.report['turns'].sort(key=lambda turn: self._turn_offsets[turn['id']])
            self.parser.report['diagnostics'].sort(key=lambda issue: issue.get('offset', -1))
            if before != [turn['id'] for turn in self.parser.report['turns']]:
                self.parser.mark_changed()
            self._order_dirty = False

    def _history(self):
        return {'has_more': self.history_start > 0, 'loaded_turns': len(self.parser.report['turns']),
                'start_offset': self.history_start, 'page_turns': self.page_turns}

    def poll(self, changes_only=False):
        update = super().poll(changes_only)
        update['history'] = self._history()
        update['loaded_older'] = 0
        return update

    def load_older(self):
        # 先处理追加或重载；旧文件被替换后不能将之前的历史页混入新会话。
        update = self.poll(changes_only=True)
        if update['reset'] or not self.history_start:
            if update['report'] is None:
                update['report'] = self._snapshot()
            return update
        before = len(self.parser.report['turns'])
        with self.source.open('rb') as stream:
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino) != self.identity or info.st_size < self.offset:
                return self.poll()
            start = page_start(stream, self.history_start, self.page_turns, self.turn_start, self.turn_id)
            older = self.parser_class(self.source)
            older.report['session'] = dict(self.parser.report['session'])
            stream.seek(start)
            while stream.tell() < self.history_start:
                offset = stream.tell()
                line = stream.readline(self.history_start - offset)
                if not line:
                    break
                self._feed_into(older, line, offset, start > 0, stream)
            self._merge_older(older)
            self.history_start = start
            self._replay_deferred(stream)
        self.parser.mark_changed()
        update.update(report=self._snapshot(), history=self._history(),
                      loaded_older=len(self.parser.report['turns']) - before)
        return update

    def _merge_older(self, older):
        for current in self.parser.report['turns']:
            identifier = current['id']
            if identifier not in older.turns:
                older.turns[identifier] = current
                older.report['turns'].append(current)
                continue
            previous = older.turns[identifier]
            for field in ('inputs', 'answers'):
                for text in current[field]:
                    if text not in previous[field]:
                        previous[field].append(text)
            keys = {(e['item_id'] or e.get('offset')) for e in previous['events']}
            previous['events'].extend(e for e in current['events'] if (e['item_id'] or e.get('offset')) not in keys)
            if current['status'] != 'unknown':
                previous['status'] = current['status']
        self.parser.turns = older.turns
        self.parser.report['turns'] = older.report['turns']
        self.parser.report['unassigned'] = older.report['unassigned'] + self.parser.report['unassigned']
        self.parser.report['diagnostics'] = older.report['diagnostics'] + self.parser.report['diagnostics']
        self.parser.seen.update(older.seen)
