"""herdr overlay: turns, files, and operation diffs."""
import argparse
import curses
import locale
import os
from pathlib import Path
import shlex
import sys
import time
import unicodedata

from .claude import ClaudeReader, reader_for
from .markdown import render as render_markdown
from .sessions import discover_sessions
from .background import BackgroundTask
from .binding import RolloutLocator


def discover_project_sessions(root, project):
    """独立浏览时同时列出当前项目的 Codex 和 Claude Code 会话。"""
    from .claude import claude_root, claude_sessions
    sessions = discover_sessions(root, project)
    try:
        sessions.extend(claude_sessions(claude_root(), project))
    except OSError:
        pass
    return sorted(sessions, key=lambda session: (-session.get('mtime', 0), str(session['path'])))


def safe_text(text):
    result = []
    for char in str(text).replace('\t', '    '):
        if unicodedata.category(char).startswith('C'):
            char = ' '
        result.append(char)
    return ''.join(result)


def cell_width(char):
    return 0 if unicodedata.combining(char) else (2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1)


def clip_text(text, width):
    """过滤日志控制字符，并按终端列宽裁剪中文文本。"""
    result = []
    used = 0
    for char in safe_text(text):
        size = cell_width(char)
        if used + size > width:
            break
        result.append(char)
        used += size
    return ''.join(result)


def wrap_text(text, width):
    """按显示列折行，续行带 ↪ 提示；不拆开普通组合附加符。"""
    if width < 2:
        raise ValueError('Wrap width must be at least 2 columns')
    continuation = '↪ ' if width >= 4 else ''
    rows = []
    current = []
    used = 0
    for char in safe_text(text):
        size = cell_width(char)
        if used + size > width:
            rows.append(''.join(current))
            current = list(continuation)
            used = len(continuation)
        current.append(char)
        used += size
    rows.append(''.join(current))
    return rows


def wrap_diff_lines(lines, width):
    return [(fragment, kind) for line, kind in lines for fragment in wrap_text(line, width)]


def wrap_runs(runs, width):
    """按显示列折行带样式的片段行；续行以 ↪ 开头并沿用被折字符的样式。"""
    if width < 2:
        raise ValueError('Wrap width must be at least 2 columns')
    rows = []
    current = []
    used = 0

    def append(text, style):
        if current and current[-1][1] == style:
            current[-1] = (current[-1][0] + text, style)
        else:
            current.append((text, style))

    for text, style in runs:
        for char in safe_text(text):
            size = cell_width(char)
            if used + size > width and used > 0:
                rows.append(current)
                current = []
                used = 0
                if width >= 4:
                    append('↪ ', style)
                    used = 2
            append(char, style)
            used += size
    rows.append(current)
    return rows


def scroll_runs(runs, columns):
    """关闭自动换行后向左横向滚动：去掉前 columns 显示列，宽字符不拆分。"""
    remaining = columns
    result = []
    for text, style in runs:
        chars = safe_text(text)
        if remaining <= 0:
            kept = chars
        else:
            pieces = []
            for char in chars:
                size = cell_width(char)
                if remaining >= size:
                    remaining -= size
                    continue
                if remaining > 0:
                    remaining = 0
                    continue
                pieces.append(char)
            kept = ''.join(pieces)
        if kept:
            if result and result[-1][1] == style:
                result[-1] = (result[-1][0] + kept, style)
            else:
                result.append((kept, style))
    return result


def run_attr(style, colors=None):
    """Markdown 片段样式到 curses 属性的映射。"""
    colors = curses.has_colors() if colors is None else colors
    if style == 'heading':
        return curses.A_BOLD | (curses.color_pair(3) if colors else 0)
    if style == 'bold':
        return curses.A_BOLD
    if style == 'bold_italic':
        return curses.A_BOLD | getattr(curses, 'A_ITALIC', curses.A_DIM)
    if style == 'italic':
        return getattr(curses, 'A_ITALIC', curses.A_DIM)
    if style in ('quote', 'strike', 'rule', 'table'):
        return curses.A_DIM
    if style in ('code', 'code_block'):
        return curses.color_pair(4) if colors else 0
    return 0


def tail_text(text, width):
    if clip_text(text, width) == text:
        return text
    return '…' + clip_text(text[::-1], max(0, width - 1))[::-1]


def group_files(turn):
    files = []
    active_paths = {}
    for event in turn['events']:
        for operation in event['operations']:
            path = operation['resolved_path'] or operation['path']
            file = active_paths.get(path)
            if file is None:
                file = {'path': path, 'operations': []}
                active_paths[path] = file
                files.append(file)
            file['operations'].append({'line': event['line'], 'offset': event.get('offset'), **operation})
            destination = operation.get('resolved_move_path') or operation.get('move_path')
            if destination:
                active_paths.pop(path, None)
                active_paths[destination] = file
                file['path'] = destination
    return files


def operation_lines(file):
    lines = [(file['path'], 'heading'), ('', 'normal')]
    for index, op in enumerate(file['operations'], 1):
        location = f" · log line {op['line']}" if op['line'] is not None else ''
        lines.append((f"Operation {index} · {op['type']}{location}", 'heading'))
        if op['move_path']:
            lines.append((f"Move to {op['resolved_move_path'] or op['move_path']}", 'heading'))
        if not op['diff']:
            lines.append(('(No text diff)', 'heading'))
        in_hunk = False
        for line in op['diff'].splitlines():
            kind = 'add' if line.startswith('+') else 'delete' if line.startswith('-') else 'normal'
            if line.startswith('@@'):
                in_hunk = True
                kind = 'heading'
            elif not in_hunk and line.startswith(('--- ', '+++ ')):
                kind = 'heading'
            lines.append((line, kind))
        lines.append(('', 'normal'))
    return lines


def conversation_runs(turn, width=40):
    """无文件修改的轮次：问题保持原文，AI 回答按 Markdown 渲染为带样式的片段行。"""
    rows = [[('Question', 'heading')], []]
    for text in turn.get('inputs', []) or ['(No question recorded)']:
        rows.extend([[(line, 'normal')] for line in text.splitlines()] or [[]])
        rows.append([])
    rows.extend([[('─' * width, 'heading')], [], [('AI Response', 'heading')], []])
    placeholder = '(AI is responding...)' if turn['status'] == 'running' else '(Turn interrupted; no final response recorded)' if turn['status'] == 'aborted' else '(No AI response recorded)'
    answers = turn.get('answers', [])
    for text in answers or [placeholder]:
        rows.extend(render_markdown(text, width) if answers else [[(text, 'normal')]])
        rows.append([])
    return rows


def conversation_lines(turn, width=40):
    """兼容接口：返回去除 Markdown 标记后的 (文本, 样式) 行。"""
    lines = []
    for runs in conversation_runs(turn, width):
        styles = {style for text, style in runs if text}
        lines.append((''.join(text for text, _ in runs), styles.pop() if len(styles) == 1 else 'normal'))
    return lines


class ReviewUI:
    def __init__(self, source=None, sessions_root=None, project=None, binding=None, config=None, diagnostic_path=None):
        self.project = Path(project or Path.cwd()).resolve()
        self.root = Path(sessions_root or Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'sessions')
        self.fixed = Path(source).resolve() if source else None
        self.binding = binding if not source else None
        self.bound_session_id = None
        self.binding_error = ''
        self.config = config
        self.notice = ''
        self._notice_until = 0
        self.editors = []
        self.editor_detail = None
        self.editor_dialog = False
        self.editor_scroll = 0
        self.sessions = []
        self.reader = None
        self.agent = None
        self.report = None
        self.error = ''
        self.turn_index = 0
        self.file_index = 0
        self.scroll = 0
        self.horizontal = 0
        self.wrap = True
        self._layout_key = None
        self._layout = []
        self.focus = 0
        self.picker = False
        self.session_index = 0
        self.follow = True
        self.next_poll = 0
        self.next_discovery = 0
        self._source_task = BackgroundTask()
        self._locator = RolloutLocator(diagnostic_path)
        self.source_diagnostics = {}
        self._rescan = False
        self._history_task = BackgroundTask()
        self._reader_version = 0
        self.loading_history = False
        self._older_step = None
        self._older_anchor = None
        self._navigation_revision = 0
        self.history = {'has_more': False, 'loaded_turns': 0, 'page_turns': 50}

    def open(self, path):
        self._reader_version += 1
        self.reader = reader_for(path, self.binding.get('agent') if self.binding else None)
        self.agent = 'claude' if isinstance(self.reader, ClaudeReader) else 'codex'
        self.history = {'has_more': False, 'loaded_turns': 0, 'page_turns': 50}
        self._older_step = None
        self._older_anchor = None
        self._navigation_revision += 1
        self.loading_history = True
        self.report = None
        self.turn_index = self.file_index = self.scroll = self.horizontal = 0
        self.follow = True
        self.error = ''
        self.next_poll = 0

    def _source_key(self):
        if self.fixed:
            return None
        if self.binding:
            return ('binding', self.binding['binary'], self.binding.get('pane_id'),
                    self.binding.get('terminal_id'), str(self.root))
        return ('discover', str(self.root), str(self.project))

    def _refresh_source(self, now):
        result = self._source_task.take()
        if result is not None:
            if result['key'] != self._source_key():
                self.next_discovery = 0
            else:
                if result['error'] is not None:
                    self.binding_error = result['error'] or 'Source lookup failed'
                    if self.binding:
                        self.source_diagnostics = result.get('diagnostics') or {
                            'stage': 'source_query', 'error': self.binding_error}
                elif self.binding:
                    value = result['value']
                    self.source_diagnostics = value.get('diagnostics', {})
                    current = value['binding']
                    self.binding.update(current)
                    if current['cwd']:
                        self.project = Path(current['cwd']).resolve()
                    identifier = current['session_id']
                    if identifier and identifier != self.bound_session_id:
                        self.bound_session_id = identifier
                        self.reader = self.report = None
                        self._reader_version += 1
                        self.turn_index = self.file_index = self.scroll = self.horizontal = 0
                    path = value['path']
                    if path is not None:
                        if self.reader is None or self.reader.source != path:
                            self.open(path)
                        self.sessions = [{'path': path, 'id': identifier}]
                    self.binding_error = value['error']
                else:
                    selected = (self.sessions[self.session_index]['path']
                                if 0 <= self.session_index < len(self.sessions) else None)
                    self.sessions = result['value']
                    self.session_index = next((i for i, session in enumerate(self.sessions)
                                               if session['path'] == selected),
                                              min(self.session_index, max(0, len(self.sessions) - 1)))
                    if self.reader is None and self.sessions:
                        self.open(self.sessions[0]['path'])
                    self.binding_error = ''
                self.error = self.binding_error
                interval = 1 if self.binding and self.reader is None else 5
                self.next_discovery = 0 if self._rescan else now + interval
        key = self._source_key()
        if key is not None and now >= self.next_discovery:
            root = self.root
            if self.binding:
                context, force = dict(self.binding), self._rescan
                operation = lambda: self._locator.binding(context, root, force)
            else:
                project = self.project
                operation = lambda: discover_project_sessions(root, project)
            if self._source_task.start(key, operation):
                self._rescan = False
                self.next_discovery = now + (1 if self.binding and self.reader is None else 5)
                if self.report is None and not self.binding_error:
                    self.binding_error = 'Locating session...'
                    self.error = self.binding_error

    def _refresh_history(self, now):
        result = self._history_task.take()
        if result is not None:
            if result['key'] != self._reader_version:
                self.next_poll = 0
            elif result['error'] is not None:
                self.loading_history = False
                self.error = 'Read failed; waiting for recovery: ' + result['error']
                self.next_poll = now + 1
            else:
                self.loading_history = False
                value = result['value']
                update = value['update']
                self.history = update['history']
                self.next_poll = now + 1
                self.error = self.binding_error
                if update['report'] is not None:
                    old_id = self.turn()['id'] if self.report and self.report['turns'] else None
                    self.report = update['report']
                    turns = self.report['turns']
                    indices = {turn['id']: i for i, turn in enumerate(turns)}
                    if update['reset']:
                        self.turn_index = self.file_index = self.scroll = self.horizontal = 0
                    if self.follow:
                        self.turn_index = max(0, len(turns) - 1)
                    elif (update['loaded_older'] and old_id in indices
                          and value.get('anchor') == (old_id, self._navigation_revision)):
                        self.turn_index = max(0, indices[old_id] + (value['step'] or 0))
                    elif old_id in indices:
                        self.turn_index = indices[old_id]
                    self.turn_index = min(self.turn_index, max(0, len(turns) - 1))
                    if turns and (old_id != self.turn()['id'] or update['reset']):
                        self.file_index = self.scroll = self.horizontal = 0
                elif self.follow and self.report and self.report['turns']:
                    latest = len(self.report['turns']) - 1
                    if self.turn_index != latest:
                        self.turn_index = latest
                        self.file_index = self.scroll = self.horizontal = 0
        if self.reader is not None and (now >= self.next_poll or self._older_step is not None):
            reader, step = self.reader, self._older_step
            anchor = self._older_anchor or ((self.turn()['id'], self._navigation_revision)
                                           if self.report and self.report['turns'] else None)

            def read():
                return {'update': reader.load_older() if step is not None else reader.poll(changes_only=True),
                        'step': step, 'anchor': anchor}

            if self._history_task.start(self._reader_version, read):
                self.loading_history = step is not None or self.report is None
                self._older_step = None
                self._older_anchor = None
                self.next_poll = now + 1

    def refresh(self, now):
        if self.notice and now >= self._notice_until:
            self.notice = ''
        running = []
        for process, detail in self.editors:
            status = process.poll()
            if status is None:
                running.append((process, detail))
            elif status:
                self.editor_failure(detail, f'Editor exited with code {status}', process.output())
            else:
                detail.update(status='Exited', output=process.output())
        self.editors = running
        self._refresh_source(now)
        if self.fixed and self.reader is None:
            self.open(self.fixed)
        self._refresh_history(now)

    def turn(self):
        return self.report['turns'][self.turn_index]

    def files(self):
        return group_files(self.turn()) if self.report and self.report['turns'] else []

    def show_notice(self, text):
        self.notice = text
        self._notice_until = time.monotonic() + 5

    def editor_failure(self, detail, error, output=''):
        detail.update(status='Failed', error=error, output=output)
        self.editor_detail = detail
        self.show_notice(f'{error}; press d for editor settings and output')
        self.editor_dialog = True
        self.editor_scroll = 0

    def editor_lines(self, width):
        from .editor import config_path
        path = config_path(self.config).resolve()
        detail = self.editor_detail or {'config_path': str(path), 'config_exists': path.exists()}
        lines = ['Config file: ' + detail['config_path'],
                 'Config source: ' + detail.get('source', 'Editor not opened yet'),
                 'Config exists: ' + ('yes' if detail.get('config_exists') else 'no'),
                 'Command: ' + (shlex.join(detail.get('argv', [])) or 'Not generated'),
                 'Status: ' + detail.get('status', 'Not started')]
        if detail.get('error'):
            lines.extend(['', 'Error: ' + detail['error']])
        if detail.get('output'):
            lines.extend(['', 'Editor output (last 16 KiB):', *detail['output'].splitlines()])
        if self.binding:
            import json
            lines = ['Session diagnostics', 'Read status: ' + (self.error or ('Log loaded' if self.report else 'Waiting for session')),
                     'Loaded turns: ' + str(len(self.report['turns']) if self.report else 0),
                     *json.dumps(self.source_diagnostics, ensure_ascii=False, indent=2).splitlines(),
                     '', 'Editor diagnostics', *lines]
        return [fragment for line in lines for fragment in wrap_text(line, width)]

    def edit_current_file(self, screen=None):
        from .editor import config_path, launch, prepare, run_terminal
        files = self.files()
        if not files:
            self.show_notice('No file to open in this turn')
            return
        path = config_path(self.config).resolve()
        detail = {'config_path': str(path), 'config_exists': path.exists(), 'source': 'Not confirmed'}
        self.editor_detail = detail
        try:
            selected = files[min(self.file_index, len(files) - 1)]
            detail.update(prepare(selected, self.config), status='Starting')
            argv = detail['argv']
            if detail['wait']:
                if screen is None:
                    raise ValueError('Terminal editors require an interactive terminal')
                curses.def_prog_mode()
                curses.endwin()
                try:
                    status, output = run_terminal(argv, self.project)
                finally:
                    curses.reset_prog_mode()
                    screen.keypad(True)
                    screen.timeout(200)
                    screen.touchwin()
                    screen.refresh()
                if status:
                    self.editor_failure(detail, f'Editor exited with code {status}', output)
                else:
                    detail.update(status='Exited', output=output)
                    self.show_notice('Returned from editor; press d for editor settings')
            else:
                self.editors.append((launch(argv, self.project), detail))
                detail['status'] = 'Started'
                self.show_notice(f'Requested editor for: {selected["path"]}; press d for settings')
        except (OSError, ValueError) as error:
            self.editor_failure(detail, f'Failed to open editor: {error}')

    def draw(self, screen):
        screen.erase()
        height, width = screen.getmaxyx()

        def put(y, x, text, attr=0, limit=None):
            if y < 0 or y >= height or x < 0 or x >= width - 1:
                return
            try:
                screen.addstr(y, x, clip_text(text, min(width - x - 1, limit if limit is not None else width)), attr)
            except curses.error:
                pass

        colors = curses.has_colors()

        def put_runs(y, x, runs, limit):
            used = 0
            for text, style in runs:
                remaining = limit - used
                if remaining <= 0:
                    break
                clipped = clip_text(text, remaining)
                if clipped:
                    put(y, x + used, clipped, run_attr(style, colors), remaining)
                    used += sum(cell_width(char) for char in clipped)

        if height < 12 or width < 72:
            put(0, 0, 'Resize to at least 72 columns x 12 rows; q to quit')
            screen.refresh()
            return
        agent = self.agent or (self.binding.get('agent') if self.binding else None)
        claude = agent == 'claude'
        put(0, 1, 'CLAUDE TURN REVIEW' if claude else 'CODEX TURN REVIEW', curses.A_BOLD)
        session = self.report['session']['id'] if self.report else self.bound_session_id or 'Waiting for session'
        put(1, 1, f"Session {session} · {'Following latest' if self.follow else 'Browsing history'}")
        if self.binding:
            source = 'Claude source' if self.binding.get('agent') == 'claude' else 'Codex source'
            put(0, 22, f"{source} {self.binding.get('pane_id') or 'Waiting for source pane'}")
        put(2, 1, str(self.reader.source) if self.reader else f'Project {self.project}')
        footer = 'Tab:panel e:edit d:info w:wrap ↑↓:move s:list f:follow r:reload q:quit'
        if self.binding:
            footer = footer.replace('s:list ', '')
        put(height - 1, 1, footer)
        if self.error or self.notice:
            put(height - 2, 1, self.error or self.notice)
        elif self.report:
            more = ' · Loading 50 older turns...' if self.loading_history else ' · ↑ at top: load 50 older turns' if self.history['has_more'] else ' · Start of history'
            put(height - 2, 1, f"Loaded {self.history['loaded_turns']} turns{more}")
        elif self.loading_history:
            put(height - 2, 1, 'Loading latest 100 turns...')
        if self.editor_dialog:
            put(4, 1, ('Session and editor diagnostics' if self.binding else 'Editor diagnostics') + ' · ↑↓/PgUp/PgDn scroll · Esc/d back', curses.A_BOLD)
            lines = self.editor_lines(width - 2)
            rows = height - 8
            self.editor_scroll = min(self.editor_scroll, max(0, len(lines) - rows))
            for y, line in enumerate(lines[self.editor_scroll:self.editor_scroll + rows], 5):
                put(y, 1, line)
            screen.refresh()
            return
        if self.picker:
            put(4, 1, 'Select session · Enter open · Esc back', curses.A_BOLD)
            start = max(0, self.session_index - (height - 8) + 1)
            for row, item in enumerate(self.sessions[start:start + height - 8], 5):
                index = start + row - 5
                put(row, 1, item['id'], curses.A_REVERSE if index == self.session_index else 0)
            if not self.sessions:
                put(5, 1, 'No sessions found for this project; a log path can be supplied on the command line.')
            screen.refresh()
            return
        left = max(22, width // 5)
        middle = max(22, width // 4)
        starts = [0, left, left + middle]
        widths = [left, middle, width - left - middle]
        turns = self.report['turns'] if self.report else []
        conversation = bool(turns and not self.turn()['events'])
        question_width = width - left - 2
        file_heading = 4
        question_rows = []
        if turns and not conversation:
            for text in self.turn().get('inputs', []) or ['(No question recorded)']:
                if question_rows:
                    question_rows.append('')
                for line in text.splitlines() or ['']:
                    question_rows.extend(wrap_text(line, question_width))
            # 为文件列表保留空间；长问题明确标记省略，避免挤走文件与差异。
            budget = max(1, (height - 10) // 2)
            if len(question_rows) > budget:
                question_rows = question_rows[:budget]
                question_rows[-1] = clip_text(question_rows[-1], question_width - 1) + '…'
            file_heading = 6 + len(question_rows)
        titles = ('Loaded turns',) if conversation else ('Loaded turns', 'Files', 'Code Diff' if self.wrap else 'Code Diff · [ ] pan')
        if conversation and self.focus == 1:
            self.focus = 2
        for index, title in enumerate(titles):
            focus = 2 if conversation and index == 1 else index
            limit = width - left - 2 if conversation and index == 1 else widths[index] - 2
            put(file_heading if index in (1, 2) else 4, starts[index] + 1, title,
                curses.A_REVERSE if self.focus == focus else curses.A_BOLD, limit)
        for x in starts[1:2] if conversation else starts[1:]:
            for y in range(file_heading if x == starts[2] else 4, height - 2):
                put(y, x, '│')
        rows = height - 8
        start = max(0, self.turn_index - rows + 1)
        for row, turn in enumerate(turns[start:start + rows], 5):
            index = start + row - 5
            title = turn['inputs'][0].splitlines()[0] if turn['inputs'] else turn['id']
            count = sum(len(event['operations']) for event in turn['events'])
            status = {'completed': 'done', 'running': 'running', 'aborted': 'aborted', 'unknown': 'unknown'}.get(turn['status'], turn['status'])
            put(row, 1, f"{index + 1} {status} {count} · {title}",
                curses.A_REVERSE if index == self.turn_index else 0, left - 2)
        if not turns:
            put(5, 1, 'No turns yet' if self.report else 'No session log', limit=left - 2)
        if conversation:
            current = self.turn()
            view_width = width - left - 2
            layout_key = ('conversation', current, view_width, self.wrap, self.horizontal)
            if layout_key != self._layout_key:
                lines = []
                for runs in conversation_runs(current, view_width):
                    if self.wrap:
                        lines.extend(wrap_runs(runs, view_width))
                    else:
                        lines.append(scroll_runs(runs, self.horizontal))
                self._layout = lines
                self._layout_key = layout_key
            lines = self._layout
            self.scroll = min(self.scroll, max(0, len(lines) - rows))
            for y, runs in enumerate(lines[self.scroll:self.scroll + rows], 5):
                put_runs(y, left + 1, runs, view_width)
            screen.refresh()
            return
        if question_rows:
            put(4, left + 1, 'Question', curses.A_BOLD, question_width)
            for row, line in enumerate(question_rows, 5):
                put(row, left + 1, line, limit=question_width)
            put(file_heading - 1, left + 1, '─' * question_width, limit=question_width)
        files = self.files()
        self.file_index = min(self.file_index, max(0, len(files) - 1))
        file_rows = height - file_heading - 3
        start = max(0, self.file_index - file_rows + 1)
        for row, file in enumerate(files[start:start + file_rows], file_heading + 1):
            index = start + row - file_heading - 1
            label = f"{len(file['operations'])}× {file['path']}"
            # 显示相对项目路径，但保留数据中的完整路径。
            label = label.replace(str(self.project) + '/', '')
            label = tail_text(label, middle - 2)
            put(row, left + 1, label, curses.A_REVERSE if index == self.file_index else 0, middle - 2)
        if not files:
            put(file_heading + 1, left + 1, 'No file changes', limit=middle - 2)
        lines = []
        if files:
            selected = files[self.file_index]
            layout_key = (selected, widths[2] - 2, self.wrap)
            if layout_key != self._layout_key:
                raw = operation_lines(selected)
                self._layout = wrap_diff_lines(raw, widths[2] - 2) if self.wrap else raw
                self._layout_key = layout_key
            lines = self._layout
        self.scroll = min(self.scroll, max(0, len(lines) - file_rows))
        for row, (line, kind) in enumerate(lines[self.scroll:self.scroll + file_rows], file_heading + 1):
            color = {'add': 1, 'delete': 2, 'heading': 3}.get(kind, 0)
            attr = curses.color_pair(color) if colors else 0
            put(row, starts[2] + 1, line if self.wrap else line[self.horizontal:], attr)
        screen.refresh()

    def key(self, key, height, screen=None):
        if key in (ord('q'), 3):
            return False
        if self.editor_dialog:
            if key in (27, ord('d')):
                self.editor_dialog = False
            elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE, ord('j'), ord('k')):
                step = -1 if key in (curses.KEY_UP, curses.KEY_PPAGE, ord('k')) else 1
                if key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
                    step *= max(1, height - 8)
                self.editor_scroll = max(0, self.editor_scroll + step)
            return True
        if key == ord('s') and not self.binding:
            self.picker = not self.picker
        elif key == 27:
            self.picker = False
        elif self.picker:
            if key in (curses.KEY_UP, ord('k')):
                self.session_index = max(0, self.session_index - 1)
            elif key in (curses.KEY_DOWN, ord('j')):
                self.session_index = min(max(0, len(self.sessions) - 1), self.session_index + 1)
            elif key in (10, 13, curses.KEY_ENTER) and self.sessions:
                self.open(self.sessions[self.session_index]['path'])
                self.picker = False
        elif key == 9:
            self.focus = (2 if self.focus == 0 else 0) if self.report and self.report['turns'] and not self.turn()['events'] else (self.focus + 1) % 3
        elif key == curses.KEY_BTAB:
            self.focus = (2 if self.focus == 0 else 0) if self.report and self.report['turns'] and not self.turn()['events'] else (self.focus - 1) % 3
        elif key == ord('e'):
            self.edit_current_file(screen)
        elif key == ord('d'):
            self.editor_dialog = True
            self.editor_scroll = 0
        elif key == ord('r'):
            self.next_poll = self.next_discovery = 0
            self._rescan = True
        elif key == ord('f'):
            self.follow = not self.follow
            self._navigation_revision += 1
            self.next_poll = 0
        elif key == ord('w'):
            self.wrap = not self.wrap
            self.scroll = self.horizontal = 0
        elif not self.wrap and key in (ord('['), ord(']')):
            self.horizontal = max(0, self.horizontal + (8 if key == ord(']') else -8))
        elif key in (curses.KEY_UP, curses.KEY_DOWN, ord('j'), ord('k'), curses.KEY_NPAGE, curses.KEY_PPAGE):
            step = -1 if key in (curses.KEY_UP, ord('k'), curses.KEY_PPAGE) else 1
            if key in (curses.KEY_NPAGE, curses.KEY_PPAGE):
                step *= max(1, height - 8)
            if self.focus == 0 and self.report:
                self.follow = False
                if self.turn_index + step < 0 and self.history['has_more']:
                    if self._older_step is None and not self.loading_history:
                        self._older_step = step
                        self._older_anchor = (self.turn()['id'], self._navigation_revision)
                    return True
                index = min(max(0, len(self.report['turns']) - 1), max(0, self.turn_index + step))
                if index != self.turn_index:
                    self._navigation_revision += 1
                self.turn_index = index
                self.file_index = self.scroll = self.horizontal = 0
            elif self.focus == 1:
                self.file_index = min(max(0, len(self.files()) - 1), max(0, self.file_index + step))
                self.scroll = self.horizontal = 0
            else:
                self.scroll = max(0, self.scroll + step)
        return True

    def close(self):
        self._source_task.close()
        self._history_task.close()
        for process, _ in self.editors:
            process.close()
        self.editors.clear()

    def run(self, screen):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_GREEN, -1)
            curses.init_pair(2, curses.COLOR_RED, -1)
            curses.init_pair(3, curses.COLOR_CYAN, -1)
            curses.init_pair(4, curses.COLOR_YELLOW, -1)
        screen.timeout(200)
        try:
            while True:
                self.refresh(time.monotonic())
                self.draw(screen)
                if not self.key(screen.getch(), screen.getmaxyx()[0], screen):
                    return
        finally:
            self.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', nargs='?', help='JSONL log; omit to browse sessions for the current project')
    parser.add_argument('--project', type=Path)
    parser.add_argument('--sessions-root', type=Path)
    parser.add_argument('--config', type=Path, help='TOML file for editor and user settings')
    parser.add_argument('--doctor', action='store_true', help='Check host connection without changing settings')
    parser.add_argument('--install', action='store_true', help='Register this plugin directory with herdr')
    parser.add_argument('--open', action='store_true', help='Verify registration and open the current Codex session overlay')
    parser.add_argument('--remove-session-hooks', action='store_true', help='Remove legacy hooks installed by this plugin')
    args = parser.parse_args()
    if args.remove_session_hooks:
        if args.doctor or args.install or args.open or args.source:
            parser.error('--remove-session-hooks cannot be combined with other actions or log paths')
        import json
        from .session_hook import remove_session_hooks
        try:
            result = remove_session_hooks()
        except (OSError, ValueError) as error:
            print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
            raise SystemExit(1)
        print(json.dumps({'ok': True, **result}, ensure_ascii=False))
        return
    if args.doctor and (args.install or args.open):
        parser.error('--doctor cannot be combined with --install/--open')
    if args.doctor or args.install or args.open:
        import json
        from .host import configure_host
        report = configure_host(args.install, args.open, args.project,
                                args.source or os.environ.get('HERDR_TURN_REVIEW_SOURCE'))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(0 if report['ok'] else 1)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error('An interactive terminal is required; use a herdr overlay or a regular terminal')
    locale.setlocale(locale.LC_ALL, '')
    source = args.source or os.environ.get('HERDR_TURN_REVIEW_SOURCE')
    binding = None
    if not source and (os.environ.get('HERDR_TURN_REVIEW_PANE') or os.environ.get('HERDR_PLUGIN_ID') == 'local.herdr-turn-review'):
        from .binding import action_pane
        try:
            pane_id = os.environ.get('HERDR_TURN_REVIEW_PANE') or action_pane()
        except ValueError as error:
            parser.error(str(error))
        binding = {'pane_id': pane_id,
                   'terminal_id': os.environ.get('HERDR_TURN_REVIEW_TERMINAL'),
                   'binary': os.environ.get('HERDR_BIN_PATH') or 'herdr'}
    try:
        from .host import ROOT
        from .diagnostics import window_trace_path
        diagnostic_path = window_trace_path(ROOT) if binding else None
        curses.wrapper(ReviewUI(source, args.sessions_root, args.project, binding, args.config,
                               diagnostic_path=diagnostic_path).run)
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
