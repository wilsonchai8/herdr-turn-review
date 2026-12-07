"""通过日志首行匹配项目目录，不查询 Git 或读取项目文件。"""
import json
from pathlib import Path


def discover_sessions(root, project):
    project = Path(project).resolve()
    sessions = []
    for path in Path(root).rglob('*.jsonl'):
        try:
            with path.open('rb') as stream:
                line = stream.readline(1024 * 1024)
            if not line.endswith(b'\n'):
                continue
            record = json.loads(line)
            if not isinstance(record, dict) or record.get('type') != 'session_meta':
                continue
            meta = record.get('payload')
            if not isinstance(meta, dict) or not isinstance(meta.get('cwd'), str):
                continue
            if Path(meta['cwd']).resolve() != project:
                continue
            sessions.append({'path': path, 'id': meta.get('id') or path.stem,
                             'mtime': path.stat().st_mtime_ns})
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return sorted(sessions, key=lambda session: (-session['mtime'], str(session['path'])))
