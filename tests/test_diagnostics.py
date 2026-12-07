import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from herdr_turn_review.binding import RolloutLocator
from herdr_turn_review.diagnostics import describe_screen, new_trace, window_trace_path, write_trace
from herdr_turn_review.tui import ReviewUI
from tests.helpers import settle
from tests.test_tui import Screen


SESSION = '00000000-0000-4000-8000-000000000001'


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.destination = self.root / '.runtime/session-diagnostics.json'

    def test_screen_trace_retains_structure_and_uuid_but_no_conversation_or_path(self):
        raw = f'› private prompt 12345\n\n• secret answer\n› \n{SESSION} · /secret/project · gpt-model'
        summary = describe_screen(raw)
        encoded = json.dumps(summary)
        for private in ('private prompt', 'secret answer', '/secret/project', 'gpt-model'):
            self.assertNotIn(private, encoded)
        self.assertIn(SESSION, encoded)
        self.assertEqual(summary['prompt_rows'], [1, 4])
        self.assertIn('<UUID>', encoded)
        self.assertFalse(summary['looks_like_turn_review'])
        self.assertTrue(describe_screen('CODEX TURN REVIEW')['looks_like_turn_review'])

    def test_trace_write_is_bounded_to_latest_file_and_owner_readable(self):
        write_trace(self.destination, {'stage': 'one'})
        write_trace(self.destination, {'stage': 'two'})
        self.assertEqual(json.loads(self.destination.read_text()), {'stage': 'two'})
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(list(self.destination.parent.iterdir())), 1)

    def test_separate_window_processes_keep_independent_diagnostics(self):
        for pid, pane in ((101, 'first'), (202, 'second')):
            with patch('herdr_turn_review.diagnostics.os.getpid', return_value=pid):
                destination = window_trace_path(self.root)
                trace = new_trace({'pane_id': pane}, self.root)
                write_trace(destination, trace)
        first = json.loads((self.root / '.runtime/session-101.json').read_text())
        second = json.loads((self.root / '.runtime/session-202.json').read_text())
        self.assertEqual((first['pid'], first['source_pane']), (101, 'first'))
        self.assertEqual((second['pid'], second['source_pane']), (202, 'second'))

    def test_reader_revision_uses_loaded_code_without_reading_disk_source(self):
        with patch('pathlib.Path.read_bytes', side_effect=AssertionError('must not hash disk source')):
            original = new_trace({}, self.root)['reader_revision']

            def different_loaded_reader(text):
                return None

            with patch('herdr_turn_review.terminal_binding.visible_session_id', different_loaded_reader):
                changed = new_trace({}, self.root)['reader_revision']
            self.assertEqual(new_trace({}, self.root)['reader_revision'], original)
        self.assertNotEqual(changed, original)

    def test_only_latest_32_process_diagnostics_are_retained(self):
        directory = self.destination.parent
        directory.mkdir()
        for index in range(35):
            (directory / f'session-{index}.json').write_text('{}')
        for name in ('session-diagnostics.json', 'session-custom.json', 'notes.json'):
            (directory / name).write_text('keep')
        current = directory / 'session-99999.json'
        write_trace(current, {'stage': 'latest'})
        self.assertEqual(len([p for p in directory.iterdir() if p.stem[8:].isdigit()]), 32)
        self.assertEqual(json.loads(current.read_text()), {'stage': 'latest'})
        for name in ('session-diagnostics.json', 'session-custom.json', 'notes.json'):
            self.assertEqual((directory / name).read_text(), 'keep')

    def test_failed_trace_write_does_not_break_source_query(self):
        trace = {'stage': 'read'}
        with patch('pathlib.Path.mkdir', side_effect=PermissionError('read only')):
            write_trace(self.destination, trace)
        self.assertIn('read only', trace['diagnostic_write_error'])

    def test_agent_query_failure_records_exact_stage_before_propagating(self):
        locator = RolloutLocator(self.destination)
        with patch('herdr_turn_review.binding.codex_agent', side_effect=ValueError('agent missing')):
            with self.assertRaisesRegex(ValueError, 'agent missing'):
                locator.binding({'binary': 'herdr', 'pane_id': 'source'}, self.root)
        trace = json.loads(self.destination.read_text())
        self.assertEqual(trace['stage'], 'agent_lookup')
        self.assertEqual(trace['error'], 'agent missing')
        self.assertEqual(trace['source_pane'], 'source')

    def test_failed_source_query_replaces_previous_success_in_diagnostic_panel(self):
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'source'},
                      diagnostic_path=self.destination)
        self.addCleanup(ui.close)
        ui.source_diagnostics = {'stage': 'log_located', 'session_id': 'outdated-success'}
        with patch('herdr_turn_review.binding.codex_agent', side_effect=ValueError('agent disappeared')):
            settle(ui, 1)
        self.assertEqual(ui.source_diagnostics['stage'], 'agent_lookup')
        self.assertEqual(ui.source_diagnostics['error'], 'agent disappeared')
        self.assertNotIn('outdated-success', json.dumps(ui.source_diagnostics))
        self.assertEqual(ui.source_diagnostics, json.loads(self.destination.read_text()))
        self.assertIn('agent disappeared', '\n'.join(ui.editor_lines(150)))

    def test_unstructured_source_error_clears_previous_success_diagnostics(self):
        ui = ReviewUI(binding={'binary': 'herdr', 'pane_id': 'source'})
        self.addCleanup(ui.close)
        ui.source_diagnostics = {'stage': 'log_located', 'session_id': 'outdated-success'}
        ui._source_task.close()
        ui._source_task.results.put({'key': ui._source_key(), 'error': 'unexpected error', 'value': None})
        ui._refresh_source(1)
        self.assertEqual(ui.source_diagnostics, {'stage': 'source_query', 'error': 'unexpected error'})

    def test_statusline_failure_records_screen_structure_and_version(self):
        agent = {'pane_id': 'source', 'terminal_id': 'terminal', 'cwd': '/project', 'session_id': None}
        with patch('herdr_turn_review.binding.codex_agent', return_value=agent), \
                patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': '› \nmodel'}), \
                patch('herdr_turn_review.process_binding.recover_session', side_effect=ValueError('no handles')):
            result = RolloutLocator(self.destination).binding({'binary': 'herdr', 'pane_id': 'source'}, self.root)
        trace = json.loads(self.destination.read_text())
        self.assertEqual(trace['stage'], 'terminal_question_match')
        self.assertEqual(trace['screen']['line_count'], 2)
        self.assertEqual(trace['process_error'], 'no handles')
        self.assertIsNone(trace['session_id'])
        self.assertEqual(len(trace['reader_revision']), 12)
        self.assertEqual(result['diagnostics'], trace)

    def test_session_trace_is_visible_in_diagnostic_panel(self):
        agent = {'pane_id': 'source', 'terminal_id': 'terminal', 'cwd': '/project', 'session_id': None}
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'source'},
                      diagnostic_path=self.destination)
        self.addCleanup(ui.close)
        with patch('herdr_turn_review.binding.codex_agent', return_value=agent), \
                patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': f'› \n{SESSION}'}):
            settle(ui, 1)
        self.assertEqual(json.loads(self.destination.read_text())['stage'], 'log_lookup')
        self.assertEqual(ui.source_diagnostics['session_id'], SESSION)
        ui.key(ord('d'), 24)
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            screen = Screen((40, 150))
            ui.draw(screen)
        text = '\n'.join(screen.writes)
        self.assertIn('Session and editor diagnostics', text)
        self.assertIn('log_lookup', text)
        self.assertIn(SESSION, text)


if __name__ == '__main__':
    unittest.main()
