import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from herdr_turn_review.binding import RolloutLocator
from herdr_turn_review.process_binding import process_candidates, recover_session
from herdr_turn_review.tui import ReviewUI
from tests.helpers import settle


SESSION = '00000000-0000-4000-8000-000000000001'
OTHER = '00000000-0000-4000-8000-000000000002'


class ProcessBindingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.root = self.home / 'sessions'
        self.root.mkdir()
        self.path = self.root / f'rollout-date-{SESSION}.jsonl'
        records = [
            {'type': 'session_meta', 'payload': {'id': SESSION, 'cwd': str(self.home)}},
            {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': 'round'}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'round',
             'item': {'type': 'UserMessage', 'content': [{'text': 'current question'}]}}},
        ]
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in records))

    def test_open_writable_rollout_recovers_exact_session(self):
        with self.path.open('ab'):
            found = process_candidates(os.getpid())
        self.assertTrue(any(c['session_id'] == SESSION and c['path'] == self.path for c in found))

    def test_read_only_rollout_and_metadata_mismatch_are_ignored(self):
        with self.path.open('rb'):
            self.assertFalse(any(c['session_id'] == SESSION for c in process_candidates(os.getpid())))
        self.path.write_text(self.path.read_text().replace(SESSION, OTHER))
        with self.path.open('ab'):
            self.assertFalse(any(c['session_id'] == SESSION for c in process_candidates(os.getpid())))

    def test_only_owned_active_writer_lock_is_accepted(self):
        locks = self.home / 'thread-writer-locks'
        locks.mkdir()
        with (locks / f'{SESSION}.lock').open('w+') as lock:
            self.assertFalse(any(c['session_id'] == SESSION for c in process_candidates(os.getpid())))
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            found = process_candidates(os.getpid())
            self.assertTrue(any(c['session_id'] == SESSION and c['root'] == self.root for c in found))

    def test_recovery_queries_only_the_source_pane_processes(self):
        result = {'ok': True, 'output': json.dumps({'result': {'process_info': {
            'pane_id': 'source', 'foreground_processes': [{'pid': os.getpid()}]}}})}
        with self.path.open('ab'), patch('herdr_turn_review.host.call', return_value=result) as call:
            recovered = recover_session('herdr', 'source')
        self.assertEqual(recovered['session_id'], SESSION)
        self.assertEqual(recovered['path'], self.path)
        self.assertEqual(call.call_args.args[1], ['pane', 'process-info', '--pane', 'source'])

    def test_shared_daemon_tui_reference_lock_identifies_session(self):
        references = self.home / 'tui-thread-reference-capabilities'
        references.mkdir()
        reference = references / SESSION
        reference.touch()
        with reference.open('rb') as lock:
            self.assertFalse(any(c['session_id'] == SESSION for c in process_candidates(os.getpid())))
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            candidates = process_candidates(os.getpid())
        self.assertEqual(candidates, [{'session_id': SESSION, 'path': None, 'root': self.root}])

    def test_reference_from_another_process_or_without_lock_is_ignored(self):
        references = self.home / 'tui-thread-reference-capabilities'
        references.mkdir()
        reference = references / SESSION
        reference.touch()
        with reference.open('rb') as holder, reference.open('rb'):
            fcntl.flock(holder.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            # 模拟不同来源 PID 的 /proc 视图；fdinfo 中的锁归属仍为本测试 PID。
            fake_proc = self.home / 'proc'
            (fake_proc / '999999').mkdir(parents=True)
            (fake_proc / '999999' / 'fd').symlink_to(f'/proc/{os.getpid()}/fd')
            (fake_proc / '999999' / 'fdinfo').symlink_to(f'/proc/{os.getpid()}/fdinfo')
            self.assertEqual(process_candidates(999999, fake_proc), [])

    def test_tui_reference_ambiguity_is_not_resolved_by_mtime(self):
        references = self.home / 'tui-thread-reference-capabilities'
        references.mkdir()
        response = {'ok': True, 'output': json.dumps({'result': {'process_info': {
            'pane_id': 'source', 'foreground_processes': [{'pid': os.getpid()}]}}})}
        with (references / SESSION).open('w+') as first, (references / OTHER).open('w+') as second:
            fcntl.flock(first.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(second.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            with patch('herdr_turn_review.host.call', return_value=response):
                with self.assertRaisesRegex(ValueError, 'multiple session'):
                    recover_session('herdr', 'source')

    def test_tui_reference_without_native_id_loads_multiple_turns_and_live_append(self):
        def turn(index):
            return [
                {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': str(index)}},
                {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': str(index),
                 'item': {'type': 'UserMessage', 'content': [{'text': f'question {index}'}]}}},
                {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': str(index),
                 'item': {'type': 'AgentMessage', 'phase': 'final_answer', 'content': [{'text': f'answer {index}'}]}}},
                {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': str(index)}}]

        records = [{'type': 'session_meta', 'payload': {'id': SESSION, 'cwd': str(self.home)}}]
        for index in range(3):
            records.extend(turn(index))
        self.path.write_text(''.join(json.dumps(record) + '\n' for record in records))
        references = self.home / 'tui-thread-reference-capabilities'
        references.mkdir()
        (references / SESSION).touch()
        # 日志本身没有打开的写入 fd，仅前台进程的真实共享引用锁可用于识别。
        def host(binary, arguments):
            if arguments == ['agent', 'list']:
                value = {'result': {'agents': [{'pane_id': 'source', 'agent': 'codex', 'cwd': str(self.home)}]}}
            elif arguments == ['pane', 'process-info', '--pane', 'source']:
                value = {'result': {'process_info': {'pane_id': 'source',
                         'foreground_processes': [{'pid': os.getpid()}]}}}
            elif arguments[:2] == ['pane', 'read']:
                return {'ok': True, 'output': ''}
            else:
                raise AssertionError(f'unexpected mutation or query: {arguments}')
            return {'ok': True, 'output': json.dumps(value)}

        ui = ReviewUI(sessions_root=self.home / 'wrong-default', binding={'binary': 'herdr', 'pane_id': 'source'})
        self.addCleanup(ui.close)
        with (references / SESSION).open('rb') as lock, patch('herdr_turn_review.host.call', side_effect=host):
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            settle(ui, 1)
            self.assertEqual(len(ui.report['turns']), 3)
            self.assertEqual(ui.bound_session_id, SESSION)
            with self.path.open('a') as stream:
                stream.write(''.join(json.dumps(record) + '\n' for record in turn(3)))
            settle(ui, 7)
        self.assertEqual(len(ui.report['turns']), 4)
        self.assertEqual(ui.turn()['answers'], ['answer 3'])
        self.assertEqual(ui.error, '')
        self.assertFalse((self.home / 'hooks.json').exists())
        self.assertFalse((self.home / 'config.toml').exists())

    def test_ambiguous_process_sessions_are_not_guessed(self):
        result = {'ok': True, 'output': json.dumps({'result': {'process_info': {
            'pane_id': 'source', 'foreground_processes': [{'pid': 123}]}}})}
        candidates = [{'session_id': SESSION, 'path': self.path, 'root': None},
                      {'session_id': OTHER, 'path': self.root / 'other.jsonl', 'root': None}]
        with patch('herdr_turn_review.host.call', return_value=result), \
                patch('herdr_turn_review.process_binding.process_candidates', return_value=candidates):
            with self.assertRaisesRegex(ValueError, 'multiple session'):
                recover_session('herdr', 'source')

    def test_missing_metadata_is_recovered_and_ui_loads_current_content(self):
        agent = {'pane_id': 'source', 'terminal_id': 'terminal', 'cwd': str(self.home), 'session_id': None}
        recovered = {'session_id': SESSION, 'path': self.path, 'root': None}
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'source'})
        with patch('herdr_turn_review.binding.codex_agent', return_value=agent), \
                patch('herdr_turn_review.process_binding.recover_session', return_value=recovered):
            settle(ui, 1)
        self.assertEqual(ui.bound_session_id, SESSION)
        self.assertEqual(ui.report['session']['id'], SESSION)
        self.assertEqual(ui.turn()['inputs'], ['current question'])
        self.assertEqual(ui.error, '')
        ui.close()

    def test_writer_lock_can_locate_custom_codex_home_without_latest_fallback(self):
        locator = RolloutLocator()
        agent = {'pane_id': 'source', 'terminal_id': 'terminal', 'cwd': str(self.home), 'session_id': None}
        recovered = {'session_id': SESSION, 'path': None, 'root': self.root}
        with patch('herdr_turn_review.binding.codex_agent', return_value=agent), \
                patch('herdr_turn_review.process_binding.recover_session', return_value=recovered):
            result = locator.binding({'binary': 'herdr', 'pane_id': 'source'}, self.home / 'wrong-default')
        self.assertEqual(result['path'], self.path)
        self.assertEqual(result['error'], '')


if __name__ == '__main__':
    unittest.main()
