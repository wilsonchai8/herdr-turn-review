import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from herdr_turn_review.binding import RolloutLocator
from herdr_turn_review.host import ROOT, configure_host
from herdr_turn_review.session_hook import MARKER, remove_session_hooks
from tests.test_host import VERSION, CURRENT, LIST, OPEN


class PassiveBindingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.path = self.home / 'hooks.json'
        self.path.write_text('{"hooks":{}}\n')
        self.config = self.home / 'config.toml'
        self.config.write_text('[features]\nhooks = false\n')
        environment = patch.dict(os.environ, {'CODEX_HOME': str(self.home), 'HERDR_ENV': '1',
                                 'HERDR_BIN_PATH': 'herdr'})
        environment.start()
        self.addCleanup(environment.stop)

    def test_missing_id_and_repeated_refresh_never_configure_or_report(self):
        agent = {'pane_id': 'source', 'terminal_id': 'terminal', 'cwd': '/project', 'session_id': None}
        locator = RolloutLocator()
        before = (self.path.read_bytes(), self.config.read_bytes())
        with patch('herdr_turn_review.binding.codex_agent', return_value=agent), \
                patch('herdr_turn_review.process_binding.recover_session', side_effect=ValueError('no writer')), \
                patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': ''}) as call:
            for force in (False, False, True):
                result = locator.binding({'binary': 'herdr', 'pane_id': 'source'}, self.home, force)
                self.assertIsNone(result['path'])
                self.assertIn('read-only process detection failed', result['error'])
                self.assertNotIn('resume', result['error'])
        self.assertEqual([entry.args[1] for entry in call.call_args_list],
                         [['pane', 'read', 'source', '--source', 'visible', '--format', 'text']] * 3)
        self.assertEqual(before, (self.path.read_bytes(), self.config.read_bytes()))

    def test_install_and_open_only_registers_and_opens_plugin(self):
        before = (self.path.read_bytes(), self.config.read_bytes())
        with patch('herdr_turn_review.host.call', side_effect=[VERSION, CURRENT,
                   {'ok': True, 'output': 'linked'}, LIST, OPEN]) as call:
            result = configure_host(install=True, open_pane=True, source=ROOT / 'examples/demo-rollout.jsonl')
        self.assertTrue(result['ok'])
        self.assertEqual(len(call.call_args_list), 5)
        self.assertFalse(any('integration' in entry.args[1] for entry in call.call_args_list))
        self.assertEqual(before, (self.path.read_bytes(), self.config.read_bytes()))

    def test_old_hook_entrypoint_does_not_read_input_or_connect(self):
        script = ROOT / 'herdr_turn_review/session_hook.py'
        process = subprocess.Popen([sys.executable, str(script), MARKER], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            # 保持 stdin 打开，确保旧入口不会等候 hook 内容或建立上报连接。
            self.assertEqual(process.wait(timeout=2), 0)
            self.assertEqual(process.stdout.read(), b'')
            self.assertEqual(process.stderr.read(), b'')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()

    def test_explicit_cleanup_preserves_native_and_user_hooks_and_permissions(self):
        native = {'type': 'command', 'command': 'bash /user/.codex/herdr-agent-state.sh session'}
        own = {'type': 'command', 'command': shlex.join(['python3', '/old plugin/session_hook.py', MARKER])}
        user = {'type': 'command', 'command': 'echo hello'}
        self.path.write_text(json.dumps({'description': 'keep', 'hooks': {
            'SessionStart': [{'matcher': 'resume', 'hooks': [native, own, user]}],
            'Stop': [{'hooks': [own]}]}}))
        self.path.chmod(0o640)
        self.assertEqual(remove_session_hooks()['removed'], 2)
        value = json.loads(self.path.read_text())
        self.assertEqual(value['description'], 'keep')
        self.assertEqual(value['hooks']['SessionStart'], [{'matcher': 'resume', 'hooks': [native, user]}])
        self.assertEqual(value['hooks']['Stop'], [])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        before = self.path.read_bytes()
        self.assertEqual(remove_session_hooks()['removed'], 0)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIn('hooks = false', self.config.read_text())

    def test_cleanup_keeps_unmarked_config_bytes_and_does_not_create_files(self):
        before = self.path.read_bytes()
        self.assertEqual(remove_session_hooks()['removed'], 0)
        self.assertEqual(self.path.read_bytes(), before)
        self.path.unlink()
        self.assertEqual(remove_session_hooks()['removed'], 0)
        self.assertFalse(self.path.exists())

    def test_cleanup_rejects_malformed_config_without_overwrite(self):
        self.path.write_text('invalid json')
        with self.assertRaises(ValueError):
            remove_session_hooks()
        self.assertEqual(self.path.read_text(), 'invalid json')

    def test_cleanup_cli_works_without_terminal_or_host_connection(self):
        own = {'command': shlex.join(['python3', '/old/session_hook.py', MARKER]), 'type': 'command'}
        self.path.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [own]}]}}))
        result = subprocess.run([str(ROOT / 'bin/herdr-turn-review'), '--remove-session-hooks'],
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['removed'], 1)


if __name__ == '__main__':
    unittest.main()
