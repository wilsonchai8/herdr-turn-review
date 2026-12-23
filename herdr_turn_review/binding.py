"""由 herdr 分屏的原生会话标识精确关联日志，不按修改时间猜测。"""
import json
import os
from pathlib import Path
import re
from collections import OrderedDict


def session_root():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'sessions'


def action_pane():
    raw = os.environ.get('HERDR_PLUGIN_CONTEXT_JSON')
    if not raw:
        return None
    try:
        context = json.loads(raw)
        pane = context.get('focused_pane_id')
        if pane is not None and (not isinstance(pane, str) or not pane):
            raise ValueError('invalid focused_pane_id')
        return pane
    except (ValueError, AttributeError) as error:
        raise ValueError(f'Cannot read herdr action context: {error}') from error


def source_root(agent):
    """Codex 与 Claude Code 的会话日志目录不同，按来源分别定位。"""
    if agent == 'claude':
        from .claude import claude_root
        return claude_root()
    return session_root()


def codex_agent(binary, pane_id, terminal_id=None):
    """读取来源分屏的 agent 信息；Codex 和 Claude Code 共用同一流程。"""
    if not pane_id and not terminal_id:
        raise ValueError('No source pane; focus Codex or Claude Code before opening the plugin')
    from .host import call
    result = call(binary, ['agent', 'list'])
    if not result['ok']:
        raise ValueError(result['error'])
    try:
        agents = json.loads(result['output'])['result']['agents']
        if not isinstance(agents, list):
            raise ValueError('agents must be a list')
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError('Cannot read the herdr agent list') from error
    matches = [a for a in agents if isinstance(a, dict) and
               (a.get('terminal_id') == terminal_id if terminal_id else a.get('pane_id') == pane_id)]
    if len(matches) != 1:
        raise ValueError('Source Codex pane not found; focus Codex and run the Current Session Diff action')
    agent = matches[0]
    native = agent.get('agent_session')
    native = native if isinstance(native, dict) else {}
    name = native.get('agent') or agent.get('agent')
    if name not in ('codex', 'claude'):
        raise ValueError('Source pane is not Codex or Claude Code; focus Codex or Claude Code before opening the plugin')
    if not isinstance(agent.get('pane_id'), str) or not agent['pane_id']:
        raise ValueError('Source Codex has no pane ID')
    identifier = native.get('value')
    terminal = agent.get('terminal_id')
    cwd = agent.get('cwd')
    return {'pane_id': agent['pane_id'], 'terminal_id': terminal if isinstance(terminal, str) else None,
            'agent': name,
            'cwd': cwd if isinstance(cwd, str) and cwd else None,
            'session_id': identifier if isinstance(identifier, str) and identifier else None}


def matches_rollout(path, identifier):
    try:
        with path.open('rb') as stream:
            line = stream.readline(1024 * 1024)
        if not line.endswith(b'\n'):
            return False
        record = json.loads(line)
        return record.get('type') == 'session_meta' and record.get('payload', {}).get('id') == identifier
    except (OSError, ValueError, AttributeError, UnicodeDecodeError):
        return False


def matches_log(path, identifier, agent='codex'):
    if agent == 'claude':
        from .claude import matches_claude_log
        return matches_claude_log(path, identifier)
    return matches_rollout(path, identifier)


def find_rollout(identifier, root=None, agent='codex'):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier):
        raise ValueError('herdr returned an invalid session ID')
    root = Path(root) if root is not None else source_root(agent)
    if agent == 'claude':
        from .claude import matches_claude_log
        pattern, validate = f'{identifier}.jsonl', matches_claude_log
    else:
        pattern, validate = f'rollout-*-{identifier}.jsonl', matches_rollout
    matches = []
    for path in root.rglob(pattern):
        if validate(path, identifier):
            matches.append(path.resolve())
    matches = sorted(set(matches))
    if not matches:
        raise ValueError('Current session identified; waiting for its log to be written; other sessions will not be selected')
    if len(matches) != 1:
        raise ValueError('Session ID matches multiple logs; cannot identify a unique source')
    return matches[0]


class RolloutLocator:
    """由单个后台工作线程使用；命中后只校验文件头，不递归扫描。"""

    def __init__(self, diagnostic_path=None):
        from .terminal_binding import TerminalLocator
        self.cache = OrderedDict()
        self.terminal_locator = TerminalLocator()
        self.diagnostic_path = diagnostic_path

    def resolve(self, identifier, root, force=False, agent='codex'):
        key = (agent, str(Path(root).resolve()), identifier)
        cached = self.cache.pop(key, None)
        if not force and cached is not None and matches_log(cached, identifier, agent):
            self.cache[key] = cached
            return cached
        path = find_rollout(identifier, root, agent)
        self.cache[key] = path
        while len(self.cache) > 16:
            self.cache.popitem(last=False)
        return path

    def remember(self, identifier, root, path, agent='codex'):
        key = (agent, str(Path(root).resolve()), identifier)
        self.cache.pop(key, None)
        self.cache[key] = path
        while len(self.cache) > 16:
            self.cache.popitem(last=False)

    def binding(self, context, root, force=False):
        from .diagnostics import new_trace, write_trace
        trace = new_trace(context, root)
        if self.diagnostic_path is not None:
            trace['diagnostic_path'] = str(self.diagnostic_path)
        try:
            result = self._binding(context, root, force, trace)
        except Exception as error:
            trace['error'] = str(error)
            write_trace(self.diagnostic_path, trace)
            error.turn_review_diagnostics = trace
            raise
        trace.update(session_id=result['binding']['session_id'],
                     session_source=result['binding'].get('session_source'),
                     log_path=str(result['path']) if result['path'] is not None else None,
                     error=result['error'])
        if result['path'] is not None:
            trace['stage'] = 'log_located'
        result['diagnostics'] = trace
        write_trace(self.diagnostic_path, trace)
        return result

    def _binding(self, context, root, force, trace):
        current = codex_agent(context['binary'], context.get('pane_id'), context.get('terminal_id'))
        agent = current.get('agent') or 'codex'
        if agent != 'codex':
            root = context.get('claude_root') or source_root(agent)
        label = 'Claude Code' if agent == 'claude' else 'Codex'
        trace.update(source_pane=current['pane_id'], source_terminal=current['terminal_id'],
                     project=current['cwd'], native_session_id=current['session_id'], agent=agent,
                     sessions_root=str(root), sessions_root_exists=Path(root).is_dir())
        identifier = current['session_id']
        recovered = None
        if not identifier:
            from .terminal_binding import visible_session_id
            screen = None
            screen_error = None
            trace['stage'] = 'terminal_read'
            try:
                screen = self.terminal_locator.read_screen(context['binary'], current['pane_id'])
            except ValueError as error:
                screen_error = error
                trace['terminal_error'] = str(error)
            else:
                from .diagnostics import describe_screen
                trace['screen'] = describe_screen(screen)
                trace['stage'] = 'statusline_parse'
                try:
                    identifier = visible_session_id(screen)
                except ValueError as error:
                    return {'binding': current, 'path': None, 'error': str(error)}
            if identifier:
                current['session_id'] = identifier
                current['session_source'] = 'terminal_statusline'
        if not identifier:
            trace['stage'] = 'process_lookup'
            from .process_binding import recover_session
            try:
                recovered = recover_session(binary=context['binary'], pane_id=current['pane_id'], agent=agent)
                identifier = recovered['session_id']
                current['session_id'] = identifier
                current['session_source'] = 'source_process'
            except ValueError as error:
                trace['process_error'] = str(error)
                trace['stage'] = 'terminal_question_match'
                try:
                    if screen_error is not None:
                        raise screen_error
                    recovered = self.terminal_locator.recover(context['binary'], current['pane_id'],
                                                              current['cwd'], root, force, screen=screen,
                                                              agent=agent)
                    identifier = recovered['session_id']
                    current['session_id'] = identifier
                    current['session_source'] = 'terminal_question'
                except ValueError as terminal_error:
                    return {'binding': current, 'path': None,
                            'error': f'Waiting for herdr to provide the current {label} session ID; terminal detection failed: {terminal_error}; read-only process detection failed: {error}'}
        try:
            trace['stage'] = 'log_lookup'
            if recovered is not None:
                path = recovered['path'] or self.resolve(identifier, recovered['root'], force, agent)
                self.remember(identifier, root, path, agent)
            else:
                path = self.resolve(identifier, root, force, agent)
            return {'binding': current, 'path': path, 'error': ''}
        except (ValueError, OSError) as error:
            return {'binding': current, 'path': None, 'error': str(error)}
