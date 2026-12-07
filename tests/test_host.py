import json
from pathlib import Path
import unittest
import tempfile
from unittest.mock import patch

from herdr_turn_review.host import PLUGIN_ID, ROOT, configure_host


def response(value):
    return {'ok': True, 'output': json.dumps(value)}


VERSION = {'ok': True, 'output': 'herdr 0.9.5'}
CURRENT = response({'result': {'pane': {'pane_id': 'actual:pane'}}})
LIST = response({'result': {'plugins': [{'plugin_id': PLUGIN_ID, 'plugin_root': str(ROOT), 'enabled': True}]}})
OPEN = response({'result': {'plugin_pane': {'pane': {'pane_id': 'opened:pane'}}}})


class HostTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        context = patch.dict('os.environ', {'HERDR_ENV': '1', 'HERDR_BIN_PATH': 'herdr-test',
                             'CODEX_HOME': folder.name}, clear=True)
        context.start()
        self.addCleanup(context.stop)

    def test_permission_failure_stops_before_mutation(self):
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, {'ok': False, 'error': 'Operation not permitted'}]) as call:
            report = configure_host(install=True, open_pane=True)
        self.assertFalse(report['ok'])
        self.assertEqual(report['actions'], [])
        self.assertEqual([entry.args[1] for entry in call.call_args_list], [['--version'], ['pane', 'current', '--current']])

    def test_outside_herdr_never_inspects_or_mutates_session(self):
        with patch.dict('os.environ', {'HERDR_ENV': '0'}), patch('herdr_turn_review.host.call', return_value=VERSION) as call:
            report = configure_host(install=True, open_pane=True)
        self.assertFalse(report['ok'])
        self.assertEqual(call.call_count, 1)

    def test_doctor_only_reads(self):
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT]) as call:
            report = configure_host()
        self.assertTrue(report['ok'])
        self.assertEqual(report['actions'], [])
        self.assertEqual(call.call_count, 2)

    def test_install_and_open_overlay_passes_absolute_source_without_split_target(self):
        fixture = ROOT / 'examples/demo-rollout.jsonl'
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT, {'ok': True, 'output': 'linked'}, LIST, OPEN]) as call:
            report = configure_host(install=True, open_pane=True, project=ROOT, source=fixture)
        self.assertTrue(report['ok'])
        self.assertEqual(report['actions'][-1]['pane_id'], 'opened:pane')
        self.assertEqual(call.call_args_list[2].args[1], ['plugin', 'link', str(ROOT)])
        command = call.call_args_list[-1].args[1]
        # herdr 的 overlay/popup 只允许活动窗口，不接受显式目标。
        self.assertNotIn('--target-pane', command)
        self.assertNotIn('--workspace', command)
        self.assertEqual(command[command.index('--placement') + 1], 'overlay')
        self.assertIn('--focus', command)
        self.assertNotIn('--direction', command)
        self.assertNotIn('--no-focus', command)
        self.assertIn(f'HERDR_TURN_REVIEW_SOURCE={fixture}', command)

    def test_wrong_registration_root_stops_open(self):
        wrong = response({'result': {'plugins': [{'plugin_id': PLUGIN_ID, 'plugin_root': '/somewhere/else'}]}})
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT, wrong]) as call:
            report = configure_host(open_pane=True)
        self.assertFalse(report['ok'])
        self.assertEqual(call.call_count, 3)

    def test_failed_link_stops_without_open(self):
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT, {'ok': False, 'error': 'denied'}]) as call:
            report = configure_host(install=True, open_pane=True)
        self.assertFalse(report['ok'])
        self.assertEqual(call.call_count, 3)

    def test_unreadable_open_result_warns_about_possible_existing_pane(self):
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT, LIST, {'ok': True, 'output': '{}'}]):
            report = configure_host(open_pane=True, source=ROOT / 'examples/demo-rollout.jsonl')
        self.assertFalse(report['ok'])
        self.assertIn('before opening again', report['actions'][-1]['error'])

    def test_invalid_project_stops_before_link(self):
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT]) as call:
            report = configure_host(install=True, project=ROOT / 'missing-project-directory')
        self.assertFalse(report['ok'])
        self.assertEqual(call.call_count, 2)

    def test_action_opens_focused_codex_with_binding_and_without_log_argument(self):
        agents = response({'result': {'agents': [{'pane_id': 'actual:pane', 'terminal_id': 'term-code',
            'agent': 'codex', 'cwd': str(ROOT), 'agent_session': {'agent': 'codex', 'value': 'native-id'}}]}})
        with patch.dict('os.environ', {'HERDR_PLUGIN_CONTEXT_JSON': json.dumps({'focused_pane_id': 'actual:pane'})}), \
                patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT, LIST, agents, OPEN]) as call:
            report = configure_host(open_pane=True)
        self.assertTrue(report['ok'])
        self.assertEqual(call.call_args_list[1].args[1], ['pane', 'get', 'actual:pane'])
        command = call.call_args_list[-1].args[1]
        self.assertEqual(command[command.index('--placement') + 1], 'overlay')
        self.assertIn('--focus', command)
        self.assertIn('HERDR_TURN_REVIEW_PANE=actual:pane', command)
        self.assertNotIn('--target-pane', command)
        self.assertIn('HERDR_TURN_REVIEW_TERMINAL=term-code', command)
        self.assertFalse(any('HERDR_TURN_REVIEW_SOURCE=' in argument for argument in command))

    def test_overlay_open_obeys_host_parameter_constraints(self):
        def server(binary, command):
            if command == ['--version']:
                return VERSION
            if command == ['pane', 'current', '--current']:
                return CURRENT
            if command == ['plugin', 'list', '--json']:
                return LIST
            if command[:3] == ['plugin', 'pane', 'open']:
                if any(argument in command for argument in ('--target-pane', '--workspace', '--direction')):
                    return {'ok': False, 'error': 'overlay and popup plugin panes target the active pane'}
                return OPEN
            raise AssertionError(command)

        with patch('herdr_turn_review.host.call', side_effect=server):
            report = configure_host(open_pane=True, source=ROOT / 'examples/demo-rollout.jsonl')
        self.assertTrue(report['ok'])
        self.assertEqual(report['actions'][-1]['pane_id'], 'opened:pane')


if __name__ == '__main__':
    unittest.main()
