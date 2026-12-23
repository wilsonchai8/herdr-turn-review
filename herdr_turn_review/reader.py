"""轮询读取追加 JSONL；偏移与解析状态均驻留内存。"""
from copy import deepcopy
import os
from pathlib import Path

from .parser import RolloutParser


class RolloutReader:
    """一个实例对应一个日志文件；poll 返回独立快照，调用者可安全筛选。"""

    parser_class = RolloutParser

    def __init__(self, source):
        self.source = Path(source)
        self.identity = None
        self.generation = 0
        self._reset()

    def _reset(self):
        self.parser = self.parser_class(self.source)
        self.offset = 0
        self.line_number = 0
        self.pending = bytearray()
        self.head = b''
        self.anchor = b''
        self._snapshot_revision = None

    def _snapshot(self):
        snapshot = deepcopy(self.parser.report)
        self._snapshot_revision = self.parser.revision
        return snapshot

    def _prepare(self, stream, info):
        pass

    def _feed(self, line, number, offset, stream=None):
        self.parser.feed(line, number)

    def _finish(self, stream):
        """在发布快照前完成子类的延迟记录处理。"""
        pass

    def poll(self, changes_only=False):
        """changes_only=True 时，只有解析结果改变才复制历史；无关日志仅推进游标。"""
        # 文件暂时消失时让调用方处理 OSError，保留已有状态等待重新出现。
        with self.source.open('rb') as stream:
            info = os.fstat(stream.fileno())
            identity = (info.st_dev, info.st_ino)
            initial = self.identity is None
            reset = None
            if self.identity is not None:
                if identity != self.identity:
                    reset = 'replaced'
                elif info.st_size < self.offset:
                    reset = 'truncated'
                elif self.offset:
                    # 检查文件头及读取位置前的短片段，发现常见原地覆盖后重读。
                    if stream.read(len(self.head)) != self.head:
                        reset = 'rewritten'
                    else:
                        stream.seek(self.offset - len(self.anchor))
                        if stream.read(len(self.anchor)) != self.anchor:
                            reset = 'rewritten'
            if reset:
                self._reset()
                self.generation += 1
            if initial or reset:
                self._prepare(stream, info)
            self.identity = identity
            stream.seek(self.offset)
            # 限定本轮读取到打开时的文件大小；追加的剩余内容留待下次。
            end = info.st_size
            read_count = 0
            record_count = 0
            while self.offset < end:
                chunk = stream.read(min(64 * 1024, end - self.offset))
                if not chunk:
                    break
                self.offset += len(chunk)
                read_count += len(chunk)
                scan = len(self.pending)
                pending_start = self.offset - len(chunk) - scan
                self.pending.extend(chunk)
                consumed = 0
                while True:
                    boundary = self.pending.find(b'\n', scan)
                    if boundary < 0:
                        break
                    self.line_number += 1
                    record_count += 1
                    self._feed(self.pending[consumed:boundary], self.line_number, pending_start + consumed, stream)
                    consumed = scan = boundary + 1
                if consumed:
                    del self.pending[:consumed]
            self._finish(stream)
            # 取读入内容对应的边界，用于下次验证；不把尾行当作坏行。
            stream.seek(0)
            self.head = stream.read(min(256, self.offset))
            stream.seek(max(0, self.offset - 256))
            self.anchor = stream.read(min(256, self.offset))
        changed = self.parser.revision != self._snapshot_revision
        snapshot = self._snapshot() if not changes_only or initial or reset or changed else None
        return {
            'generation': self.generation,
            'reset': reset,
            'bytes_read': read_count,
            'records_read': record_count,
            'offset': self.offset,
            'pending_bytes': len(self.pending),
            'report': snapshot,
        }
