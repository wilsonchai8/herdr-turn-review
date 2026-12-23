"""从Codex source 进程的日志或实际持有的会话锁识别，不猜测最近日志。"""
import os
import json
from pathlib import Path
import re


UUID = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'


def process_candidates(pid, proc_root=Path('/proc')):
    from .binding import matches_rollout
    process = Path(proc_root) / str(pid)
    candidates = []
    try:
        descriptors = list((process / 'fd').iterdir())
    except OSError:
        return candidates
    for descriptor in descriptors:
        try:
            path = descriptor.readlink()
            info = (process / 'fdinfo' / descriptor.name).read_text()
            flags = re.search(r'^flags:\s+([0-7]+)', info, re.MULTILINE)
            if not flags:
                continue
            writable = (int(flags.group(1), 8) & os.O_ACCMODE) in (os.O_WRONLY, os.O_RDWR)
            rollout = re.fullmatch(r'rollout-.*-(' + UUID + r')\.jsonl', path.name)
            if writable and rollout and matches_rollout(path, rollout.group(1)):
                candidates.append({'session_id': rollout.group(1), 'path': path.resolve(), 'root': None})
            lock = re.fullmatch('(' + UUID + r')\.lock', path.name)
            owns_lock = re.search(r'^lock:.*\bWRITE\s+' + str(pid) + r'\s', info, re.MULTILINE)
            if writable and lock and path.parent.name == 'thread-writer-locks' and owns_lock:
                candidates.append({'session_id': lock.group(1), 'path': None,
                                   'root': path.parent.parent / 'sessions'})
            # 使用共享后台服务时，前台 TUI 可能只保留会话引用锁，日志由服务写入。
            # 只接受该 PID 的 fdinfo 明确列出的锁；目录中的历史空文件不算关联。
            reference = re.fullmatch(UUID, path.name)
            owns_reference = re.search(r'^lock:.*\b(?:READ|WRITE)\s+' + str(pid) + r'\s', info, re.MULTILINE)
            if reference and path.parent.name == 'tui-thread-reference-capabilities' and owns_reference:
                candidates.append({'session_id': path.name, 'path': None,
                                   'root': path.parent.parent / 'sessions'})
        except (OSError, ValueError):
            continue
    return candidates


def foreground_pids(binary, pane_id):
    from .host import call
    result = call(binary, ['pane', 'process-info', '--pane', pane_id])
    if not result['ok']:
        raise ValueError(result['error'])
    try:
        info = json.loads(result['output'])['result']['process_info']
        if info.get('pane_id') != pane_id:
            raise ValueError('Source pane mismatch')
        processes = info.get('foreground_processes', [])
        if not isinstance(processes, list):
            raise ValueError('Invalid process list')
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f'Cannot read source pane processes: {error}') from error
    return [process['pid'] for process in processes
            if isinstance(process, dict) and isinstance(process.get('pid'), int)
            and not isinstance(process['pid'], bool) and process['pid'] > 0]


def recover_session(binary, pane_id, agent='codex'):
    pids = foreground_pids(binary, pane_id)
    if agent == 'claude':
        from .claude import registry_session
        if not pids:
            raise ValueError('No foreground process for the source pane')
        return registry_session(pids)
    candidates = []
    for pid in pids:
        candidates.extend(process_candidates(pid))
    identifiers = {item['session_id'] for item in candidates}
    if not identifiers:
        raise ValueError('No confirmed log, writer lock, or TUI session reference lock found (possibly no /proc access)')
    if len(identifiers) != 1:
        raise ValueError('Source process references multiple sessions; cannot identify a unique session')
    paths = {item['path'] for item in candidates if item['path'] is not None}
    if len(paths) > 1:
        raise ValueError('Source process writes multiple session logs; cannot identify a unique session')
    if paths:
        return {'session_id': identifiers.pop(), 'path': paths.pop(), 'root': None}
    roots = {item['root'] for item in candidates}
    if len(roots) != 1:
        raise ValueError('Source process references multiple session directories; cannot identify a unique session')
    return {'session_id': identifiers.pop(), 'path': None, 'root': roots.pop()}
