import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import settle

from herdr_turn_review.binding import codex_agent, find_rollout
from herdr_turn_review.tui import ReviewUI


FIXTURE = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'


def agents(identifier='demo-session', pane='codex-pane', kind='codex'):
    return {'ok': True, 'output': json.dumps({'result': {'agents': [
        {'pane_id': pane, 'terminal_id': 'terminal-code', 'agent': kind,
         'agent_session': {'agent': kind, 'value': identifier}},
        {'pane_id': 'other-pane', 'agent': 'codex', 'agent_session': {'value': 'other-session'}},
    ]}})}


class BindingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict('os.environ', {'CODEX_HOME': str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        self.source = self.root / 'rollout-date-demo-session.jsonl'
        self.source.write_bytes(FIXTURE.read_bytes())
        self.other = self.root / 'rollout-date-other-session.jsonl'
        self.other.write_bytes(FIXTURE.read_bytes().replace(b'demo-session', b'other-session'))

    def refresh(self, ui, now):
        settle(ui, now)

    def test_exact_native_id_ignores_newer_same_project_session(self):
        self.assertEqual(find_rollout('demo-session', self.root), self.source)
        with patch('herdr_turn_review.host.call', return_value=agents()):
            current = codex_agent('herdr', 'codex-pane')
        self.assertEqual(current['session_id'], 'demo-session')

    def test_filename_match_requires_matching_metadata(self):
        self.source.write_bytes(self.source.read_bytes().replace(b'demo-session', b'wrong-session'))
        with self.assertRaises(ValueError):
            find_rollout('demo-session', self.root)

    def test_session_path_injection_rejected(self):
        with self.assertRaises(ValueError):
            find_rollout('../*', self.root)

    def test_multiple_matching_logs_are_not_guessed(self):
        subdirectory = self.root / 'copy'
        subdirectory.mkdir()
        (subdirectory / self.source.name).write_bytes(self.source.read_bytes())
        with self.assertRaisesRegex(ValueError, 'multiple logs'):
            find_rollout('demo-session', self.root)

    def test_stable_terminal_follows_moved_pane(self):
        with patch('herdr_turn_review.host.call', return_value=agents(pane='moved-pane')):
            result = codex_agent('herdr', 'old-pane', 'terminal-code')
        self.assertEqual(result['pane_id'], 'moved-pane')

    def test_wrong_agent_is_rejected(self):
        with patch('herdr_turn_review.host.call', return_value=agents(kind='claude')):
            with self.assertRaisesRegex(ValueError, 'is not Codex'):
                codex_agent('herdr', 'codex-pane')

    def test_bound_ui_switches_when_codex_native_session_changes(self):
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'codex-pane'})
        with patch('herdr_turn_review.host.call', return_value=agents()):
            self.refresh(ui, 1)
        self.assertEqual(ui.report['session']['id'], 'demo-session')
        self.assertEqual(ui.reader.source, self.source)
        with patch('herdr_turn_review.host.call', return_value=agents('other-session')):
            self.refresh(ui, 7)
        self.assertEqual(ui.report['session']['id'], 'other-session')
        self.assertEqual(ui.reader.source, self.other)

    def test_missing_native_id_keeps_history_with_explicit_waiting_state(self):
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'codex-pane'})
        with patch('herdr_turn_review.host.call', return_value=agents()):
            self.refresh(ui, 1)
        with patch('herdr_turn_review.host.call', return_value=agents(None)):
            self.refresh(ui, 7)
        self.assertEqual(ui.report['session']['id'], 'demo-session')
        self.assertIn('Waiting for herdr', ui.error)

    def test_new_session_without_file_clears_old_view_and_waits(self):
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'codex-pane'})
        with patch('herdr_turn_review.host.call', return_value=agents()):
            self.refresh(ui, 1)
        with patch('herdr_turn_review.host.call', return_value=agents('not-written')):
            self.refresh(ui, 7)
        self.assertIsNone(ui.report)
        self.assertIsNone(ui.reader)
        self.assertIn('waiting for its log', ui.error)

    def test_initial_missing_id_does_not_choose_latest_project_log(self):
        ui = ReviewUI(sessions_root=self.root, project='/example/project',
                      binding={'binary': 'herdr', 'pane_id': 'codex-pane'})
        with patch('herdr_turn_review.host.call', return_value=agents(None)):
            self.refresh(ui, 1)
        self.assertIsNone(ui.reader)
        self.assertIn('Waiting for herdr', ui.error)


if __name__ == '__main__':
    unittest.main()
