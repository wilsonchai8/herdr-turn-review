"""旧 hook 入口已停用；仅保留用户显式调用的配置清理。"""
import json
import os
from pathlib import Path
import shlex
import tempfile


MARKER = '--herdr-turn-review-session'


def remove_session_hooks():
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    path = home / 'hooks.json'
    if not path.exists():
        return {'path': str(path), 'removed': 0}
    document = json.loads(path.read_text())
    if not isinstance(document, dict) or not isinstance(document.get('hooks', {}), dict):
        raise ValueError('Invalid hooks.json format; file left unchanged')
    removed = 0
    for groups in document.get('hooks', {}).values():
        if not isinstance(groups, list):
            continue
        for group in groups[:]:
            if not isinstance(group, dict) or not isinstance(group.get('hooks'), list):
                continue
            remaining = []
            for handler in group['hooks']:
                owned = False
                if isinstance(handler, dict) and isinstance(handler.get('command'), str):
                    try:
                        command = shlex.split(handler['command'])
                        owned = (len(command) == 3 and Path(command[1]).name == 'session_hook.py'
                                 and command[2] == MARKER)
                    except ValueError:
                        pass
                if owned:
                    removed += 1
                else:
                    remaining.append(handler)
            if remaining != group['hooks']:
                if remaining:
                    group['hooks'] = remaining
                else:
                    groups.remove(group)
    if not removed:
        return {'path': str(path), 'removed': 0}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=home, delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, path.stat().st_mode & 0o777)
            stream.write(json.dumps(document, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {'path': str(path), 'removed': removed}


# 旧配置仍可能指向本文件；直接执行时立即退出，不读取 stdin、不连接宿主。
