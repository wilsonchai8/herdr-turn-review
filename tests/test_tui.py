import curses
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import tomllib
from unittest.mock import patch

from tests.helpers import settle

from herdr_turn_review import parse_rollout
from herdr_turn_review.sessions import discover_sessions
from herdr_turn_review.tui import ReviewUI, clip_text, group_files, operation_lines, tail_text, wrap_text, wrap_diff_lines, cell_width


FIXTURE = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'


def file_operation(path, destination=None, kind='update', line=1):
    return {'path': str(path), 'resolved_path': str(path), 'type': kind,
            'move_path': str(destination) if destination is not None else None,
            'resolved_move_path': str(destination) if destination is not None else None,
            'diff': f'@@ -1 +{line} @@\n-old\n+new\n'}


class Screen:
    def __init__(self, size=(24, 100)):
        self.size = size
        self.writes = []
        self.cells = []
        self.attributes = []

    def getmaxyx(self):
        return self.size

    def erase(self):
        self.writes.clear()
        self.cells.clear()
        self.attributes.clear()

    def addstr(self, y, x, text, attr):
        self.writes.append(text)
        self.cells.append((y, x, text))
        self.attributes.append((y, x, text, attr))

    def refresh(self):
        pass


class UITest(unittest.TestCase):
    def test_history_picker_keeps_selected_record_after_background_reorder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = {'path': root / 'first.jsonl', 'id': 'first'}
            second = {'path': root / 'second.jsonl', 'id': 'second'}
            ui = ReviewUI(project=root, sessions_root=root)
            self.addCleanup(ui.close)
            ui.sessions = [first, second]
            ui.open(first['path'])
            ui.picker = True
            ui._source_task.close()
            ui._source_task.results.put({'key': ui._source_key(), 'value': [second, first], 'error': None})
            ui._refresh_source(1)
            self.assertEqual(ui.sessions[ui.session_index]['id'], 'first')
            ui.key(10, 24)
            self.assertEqual(ui.reader.source, first['path'])
            self.assertFalse(ui.picker)

    def test_history_picker_handles_selected_record_removal_and_empty_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = {'path': root / 'first.jsonl', 'id': 'first'}
            second = {'path': root / 'second.jsonl', 'id': 'second'}
            ui = ReviewUI(project=root, sessions_root=root)
            self.addCleanup(ui.close)
            ui.sessions = [first, second]
            ui.session_index = 1
            ui.open(first['path'])
            ui._source_task.close()
            for listing in ([first], []):
                ui._source_task.results.put({'key': ui._source_key(), 'value': listing, 'error': None})
                ui._refresh_source(1)
                self.assertEqual(ui.session_index, 0)

    def test_rename_chain_groups_operations_at_the_final_path(self):
        first = file_operation('/project/a.py', '/project/b.py')
        second = file_operation('/project/b.py', '/project/c.py')
        turn = {'events': [{'line': 1, 'operations': [first]}, {'line': 2, 'operations': [second]}]}
        files = group_files(turn)
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]['path'], '/project/c.py')
        self.assertEqual([op['line'] for op in files[0]['operations']], [1, 2])
        self.assertEqual(first['resolved_path'], '/project/a.py')
        self.assertEqual(second['resolved_path'], '/project/b.py')

    def test_recreating_old_path_after_rename_keeps_files_separate(self):
        operations = [file_operation('/project/a.py', '/project/b.py'),
                      file_operation('/project/a.py', kind='add'), file_operation('/project/b.py')]
        turn = {'events': [{'line': i, 'operations': [operation]} for i, operation in enumerate(operations)]}
        files = group_files(turn)
        self.assertEqual([file['path'] for file in files], ['/project/b.py', '/project/a.py'])
        self.assertEqual([op['line'] for op in files[0]['operations']], [0, 2])
        self.assertEqual([op['line'] for op in files[1]['operations']], [1])

    def test_delete_and_recreate_without_rename_stays_in_one_path_group(self):
        operations = [file_operation('/project/a.py', kind='delete'),
                      file_operation('/project/a.py', kind='add')]
        files = group_files({'events': [{'line': 1, 'operations': operations}]})
        self.assertEqual(len(files), 1)
        self.assertEqual([op['type'] for op in files[0]['operations']], ['delete', 'add'])

    def test_discovery_filters_project_and_invalid_records(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'project'
            rows = [
                ('valid', {'type': 'session_meta', 'payload': {'id': 'matching', 'cwd': str(project)}}),
                ('other', {'type': 'session_meta', 'payload': {'id': 'other', 'cwd': str(root / 'elsewhere')}}),
                ('bad-shape', []),
            ]
            for name, row in rows:
                (root / f'{name}.jsonl').write_text(json.dumps(row) + '\n')
            (root / 'bad.jsonl').write_text('invalid\n')
            (root / 'partial.jsonl').write_text('{')
            found = discover_sessions(root, project)
            self.assertEqual([item['id'] for item in found], ['matching'])

    def test_group_preserves_repeated_file_operations(self):
        turn = parse_rollout(FIXTURE)['turns'][0]
        turn['events'].append({**turn['events'][0], 'line': 9})
        files = group_files(turn)
        self.assertEqual(len(files), 1)
        self.assertEqual([op['line'] for op in files[0]['operations']], [4, 9])
        lines = operation_lines(files[0])
        self.assertTrue(any('Operation 2' in text for text, _ in lines))
        self.assertTrue(any(kind == 'add' for _, kind in lines))

    def test_hunk_content_starting_with_header_prefix_keeps_add_delete_color(self):
        file = {'path': 'test.sql', 'operations': [{'line': None, 'type': 'update', 'move_path': None,
                'diff': '--- test.sql\n+++ test.sql\n@@ -1 +1 @@\n--- old SQL comment\n+++ new value\n'
                        '@@ -3 +3 @@\n--- another comment\n+++ another value\n'}]}
        lines = operation_lines(file)
        self.assertIn(('--- test.sql', 'heading'), lines)
        self.assertIn(('+++ test.sql', 'heading'), lines)
        self.assertIn(('--- old SQL comment', 'delete'), lines)
        self.assertIn(('+++ new value', 'add'), lines)
        self.assertIn(('--- another comment', 'delete'), lines)
        self.assertIn(('+++ another value', 'add'), lines)

    def test_selection_live_poll_and_file_switch(self):
        ui = ReviewUI(FIXTURE)
        settle(ui, 1)
        self.assertEqual(ui.turn_index, 1)
        ui.key(curses.KEY_UP, 24)
        self.assertFalse(ui.follow)
        self.assertEqual(ui.turn_index, 0)
        settle(ui, 3)
        self.assertEqual(ui.turn_index, 0)
        ui.key(ord('f'), 24)
        settle(ui, 4)
        self.assertEqual(ui.turn_index, 1)
        ui.key(9, 24)
        ui.key(9, 24)
        ui.key(curses.KEY_NPAGE, 24)
        self.assertGreater(ui.scroll, 0)
        ui.key(ord('s'), 24)
        ui.sessions = [{'path': FIXTURE, 'id': 'demo'}]
        ui.key(10, 24)
        self.assertFalse(ui.picker)
        self.assertEqual(ui.scroll, 0)
        self.assertIsNone(ui.report)
        self.assertFalse(ui.key(ord('q'), 24))

    def test_draw_diff_and_small_terminal(self):
        ui = ReviewUI(FIXTURE)
        settle(ui, 1)
        screen = Screen()
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
            text = '\n'.join(screen.writes)
            self.assertIn('Code Diff', text)
            self.assertIn("+    return '你好'", text)
            self.assertIn('hello.py', text)
            screen.size = (5, 30)
            ui.draw(screen)
        self.assertIn('Resize to at least', '\n'.join(screen.writes))

    def test_text_clipping_and_control_characters(self):
        self.assertEqual(clip_text('中文ab', 5), '中文a')
        self.assertNotIn('\x1b', clip_text('\x1b[31mred', 30))
        self.assertEqual(tail_text('/long/directory/hello.py', 12), '…ry/hello.py')

    def test_english_empty_state_and_shortcuts_fit_minimum_terminal(self):
        ui = ReviewUI(FIXTURE)
        self.addCleanup(ui.close)
        settle(ui, 1)
        ui.report['turns'] = []
        screen = Screen((12, 72))
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        self.assertIn('Loaded turns', screen.writes)
        self.assertIn('Files', screen.writes)
        self.assertIn('Code Diff', screen.writes)
        self.assertIn('No turns yet', screen.writes)
        self.assertIn('No file changes', screen.writes)
        self.assertTrue(any(y == 11 and text.endswith('q:quit') for y, _, text in screen.cells))

    def test_reader_error_retains_existing_view(self):
        ui = ReviewUI(FIXTURE)
        settle(ui, 1)
        original = ui.report
        with patch.object(ui.reader, 'poll', side_effect=FileNotFoundError('missing')):
            settle(ui, 3)
        self.assertIs(ui.report, original)
        self.assertIn('waiting for recovery', ui.error)

    def test_manifest_and_launcher_from_another_directory(self):
        root = FIXTURE.parents[1]
        manifest = tomllib.loads((root / 'herdr-plugin.toml').read_text())
        launcher = root / manifest['panes'][0]['command'][0]
        self.assertEqual(manifest['id'], 'local.herdr-turn-review')
        self.assertEqual(manifest['panes'][0]['placement'], 'overlay')
        self.assertTrue(os.access(launcher, os.X_OK))
        result = subprocess.run([str(launcher), '--help'], cwd='/tmp', capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--sessions-root', result.stdout)

    def test_wrap_preserves_long_code_and_color(self):
        source = '+    variable = ' + 'a' * 80
        rows = wrap_diff_lines([(source, 'add'), ('', 'normal')], 20)
        restored = rows[0][0] + ''.join(text.removeprefix('↪ ') for text, _ in rows[1:-1])
        self.assertEqual(restored, source)
        self.assertTrue(all(kind == 'add' for _, kind in rows[:-1]))
        self.assertEqual(rows[-1], ('', 'normal'))
        self.assertTrue(all(sum(cell_width(char) for char in text) <= 20 for text, _ in rows))

    def test_wrap_handles_chinese_tabs_and_combining_marks(self):
        source = '中文\tabc e\u0301中文结束'
        rows = wrap_text(source, 8)
        restored = rows[0] + ''.join(row.removeprefix('↪ ') for row in rows[1:])
        self.assertEqual(restored, source.replace('\t', '    '))
        self.assertTrue(all(sum(cell_width(char) for char in row) <= 8 for row in rows))
        self.assertFalse(any(row.startswith('↪ \u0301') for row in rows))
        self.assertEqual(wrap_text('', 8), [''])

    def test_diff_reflows_on_resize_and_scroll_reaches_end(self):
        ui = ReviewUI(FIXTURE)
        settle(ui, 1)
        diff = '+' + 'long_value_' * 40 + 'END_OF_LINE'
        ui.report['turns'][-1]['events'][0]['operations'][0]['diff'] = diff
        screen = Screen((24, 110))
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
            wide_count = len(ui._layout)
            screen.size = (24, 72)
            ui.draw(screen)
            self.assertGreater(len(ui._layout), wide_count)
            ui.scroll = 10000
            ui.draw(screen)
        self.assertIn('END_OF_LINE', '\n'.join(screen.writes))

    def test_wrap_toggle_preserves_manual_horizontal_mode(self):
        ui = ReviewUI()
        self.assertTrue(ui.wrap)
        ui.key(ord(']'), 24)
        self.assertEqual(ui.horizontal, 0)
        ui.key(ord('w'), 24)
        self.assertFalse(ui.wrap)
        ui.key(ord(']'), 24)
        self.assertEqual(ui.horizontal, 8)
        ui.key(ord('w'), 24)
        self.assertTrue(ui.wrap)
        self.assertEqual(ui.horizontal, 0)


if __name__ == '__main__':
    unittest.main()
