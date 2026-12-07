from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from herdr_turn_review import RolloutReader, parse_rollout
from herdr_turn_review.__main__ import main, render_text


FIXTURE = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'session.jsonl'
        self.path.write_bytes(b'')
        self.reader = RolloutReader(self.path)

    def append(self, data):
        with self.path.open('ab') as stream:
            stream.write(data)

    def test_append_only_and_snapshot_isolation(self):
        lines = FIXTURE.read_bytes().splitlines(keepends=True)
        self.append(b''.join(lines[:4]))
        first = self.reader.poll()
        self.assertEqual(first['records_read'], 4)
        self.assertEqual(first['report']['turns'][0]['status'], 'running')
        first['report']['turns'].clear()
        idle = self.reader.poll()
        self.assertEqual(idle['bytes_read'], 0)
        self.assertEqual(idle['records_read'], 0)
        self.assertEqual(len(idle['report']['turns']), 1)
        rest = b''.join(lines[4:])
        self.append(rest)
        second = self.reader.poll()
        self.assertEqual(second['bytes_read'], len(rest))
        self.assertEqual(second['report'], parse_rollout(self.path))
        self.assertIsNone(second['reset'])

    def test_partial_utf8_and_missing_newline(self):
        row = {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 't',
               'item': {'type': 'UserMessage', 'content': [{'text': '中文'}]}}}
        raw = json.dumps(row, ensure_ascii=False).encode()
        split = raw.index('中'.encode()) + 1
        self.append(raw[:split])
        first = self.reader.poll()
        self.assertEqual(first['records_read'], 0)
        self.assertEqual(first['pending_bytes'], split)
        self.append(raw[split:])
        self.assertEqual(self.reader.poll()['records_read'], 0)
        self.append(b'\n')
        final = self.reader.poll()
        self.assertEqual(final['records_read'], 1)
        self.assertEqual(final['pending_bytes'], 0)
        self.assertEqual(final['report']['turns'][0]['inputs'], ['中文'])
        self.assertEqual(final['report']['diagnostics'], [])

    def test_duplicate_bad_line_and_source_line(self):
        lines = FIXTURE.read_bytes().splitlines(keepends=True)
        self.append(b''.join(lines))
        self.reader.poll()
        self.append(b'bad json\n' + lines[3])
        result = self.reader.poll()
        self.assertEqual(len(result['report']['turns'][0]['events']), 1)
        self.assertEqual(result['report']['diagnostics'], [
            {'line': 11, 'kind': 'invalid_json_record'},
            {'line': 12, 'kind': 'duplicate_file_change'},
        ])

    def test_truncate_clears_pending_and_old_state(self):
        self.path.write_bytes(FIXTURE.read_bytes() + b'{"unfinished":')
        self.reader.poll()
        self.path.write_bytes(b'')
        cleared = self.reader.poll()
        self.assertEqual(cleared['reset'], 'truncated')
        self.assertEqual(cleared['generation'], 1)
        self.assertEqual(cleared['pending_bytes'], 0)
        self.assertEqual(cleared['report']['turns'], [])
        self.append(FIXTURE.read_bytes())
        self.assertEqual(self.reader.poll()['report'], parse_rollout(self.path))

    def test_replace_and_temporary_disappearance(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll()
        old_path = self.path.with_suffix('.old')
        self.path.rename(old_path)
        with self.assertRaises(FileNotFoundError):
            self.reader.poll()
        self.path.write_bytes(FIXTURE.read_bytes().replace(b'demo-session', b'next-session'))
        result = self.reader.poll()
        self.assertEqual(result['reset'], 'replaced')
        self.assertEqual(result['report']['session']['id'], 'next-session')
        self.assertEqual(len(result['report']['turns']), 2)

    def test_same_inode_same_size_overwrite(self):
        raw = FIXTURE.read_bytes()
        self.path.write_bytes(raw)
        self.reader.poll()
        self.path.write_bytes(raw.replace(b'demo-session', b'next-session'))
        result = self.reader.poll()
        self.assertEqual(result['reset'], 'rewritten')
        self.assertEqual(result['report']['session']['id'], 'next-session')

    def test_rewrite_at_read_boundary(self):
        raw = FIXTURE.read_bytes()
        self.path.write_bytes(raw)
        self.reader.poll()
        # 文件头不变，仅原地改变末尾。
        with self.path.open('r+b') as stream:
            stream.seek(len(raw) - 2)
            stream.write(b' \n')
        self.assertEqual(self.reader.poll()['reset'], 'rewritten')

    def test_renderer_does_not_repeat_existing_diff(self):
        full = parse_rollout(FIXTURE)
        old = deepcopy(full)
        old['turns'] = old['turns'][:1]
        output = io.StringIO()
        with redirect_stdout(output):
            render_text(full, previous=old)
        self.assertNotIn('新增一个问候函数', output.getvalue())
        self.assertNotIn('add /example', output.getvalue())
        self.assertIn('update /example', output.getvalue())
        output = io.StringIO()
        with redirect_stdout(output):
            render_text(full, previous=full)
        self.assertEqual(output.getvalue(), '')

    def test_cli_watch_json_snapshot_and_clean_interrupt(self):
        output = io.StringIO()
        with patch('sys.argv', ['herdr_turn_review', str(FIXTURE), '--watch', '--format', 'json']), \
                patch('herdr_turn_review.__main__.time.sleep', side_effect=KeyboardInterrupt), \
                redirect_stdout(output):
            main()
        snapshot = json.loads(output.getvalue())
        self.assertEqual(snapshot['type'], 'snapshot')
        self.assertEqual(snapshot['generation'], 0)
        self.assertEqual(len(snapshot['report']['turns']), 2)

    def test_large_line_crosses_read_chunks(self):
        row = {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'large',
               'item': {'type': 'UserMessage', 'content': [{'text': '中文' * 30000}]}}}
        self.append((json.dumps(row, ensure_ascii=False) + '\n').encode())
        report = self.reader.poll()
        self.assertEqual(report['records_read'], 1)
        self.assertEqual(report['pending_bytes'], 0)
        self.assertEqual(report['report'], parse_rollout(self.path))

    def test_idle_fast_path_avoids_copying_history(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll(changes_only=True)
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('unexpected copy')):
            idle = self.reader.poll(changes_only=True)
            self.assertIsNone(idle['report'])
            self.append(b'{"unfinished":')
            partial = self.reader.poll(changes_only=True)
            self.assertIsNone(partial['report'])
            self.assertGreater(partial['pending_bytes'], 0)
        self.assertIsNotNone(self.reader.poll()['report'])

    def test_irrelevant_complete_records_advance_cursor_without_copying(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll(changes_only=True)
        previous_offset = self.reader.offset
        records = [
            {'type': 'event_msg', 'payload': {'type': 'token_count'}},
            {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': 'ignored'}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {'type': 'CommandExecution'}}},
        ] * 100
        raw = b''.join((json.dumps(row) + '\n').encode() for row in records)
        self.append(raw)
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('unexpected snapshot copy')):
            update = self.reader.poll(changes_only=True)
            self.assertIsNone(update['report'])
            self.assertEqual(update['records_read'], 300)
            self.assertEqual(update['bytes_read'], len(raw))
            self.assertEqual(update['offset'], previous_offset + len(raw))
            self.assertIsNone(self.reader.poll(changes_only=True)['report'])

    def test_repeated_metadata_context_input_and_status_do_not_copy(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll(changes_only=True)
        original = [json.loads(row) for row in FIXTURE.read_bytes().splitlines()]
        repeated = [original[0], {'type': 'turn_context', 'payload': {
            'turn_id': 'demo-turn-2', 'cwd': '/example/project'}}, original[6], original[-1]]
        self.append(b''.join((json.dumps(row) + '\n').encode() for row in repeated))
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('unexpected snapshot copy')):
            self.assertIsNone(self.reader.poll(changes_only=True)['report'])

    def test_result_changes_still_publish_snapshots_without_file_changes(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll(changes_only=True)
        records = [
            {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': 'new-turn'}},
            {'type': 'turn_context', 'payload': {'turn_id': 'new-turn', 'cwd': '/changed'}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'new-turn',
             'item': {'type': 'UserMessage', 'content': [{'text': 'new input'}]}}},
            {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 'new-turn'}},
            {'type': 'session_meta', 'payload': {'id': 'demo-session', 'cwd': '/changed', 'cli_version': 'new'}},
        ]
        for row in records:
            with self.subTest(kind=row['payload'].get('type', row['type'])):
                self.append((json.dumps(row) + '\n').encode())
                update = self.reader.poll(changes_only=True)
                self.assertIsNotNone(update['report'])
                self.assertEqual(update['report'], parse_rollout(self.path))

    def test_new_file_change_still_copies_once_after_noise(self):
        rows = FIXTURE.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(b''.join(rows[:3]))
        self.reader.poll(changes_only=True)
        self.append(b'{"type":"event_msg","payload":{"type":"token_count"}}\n' + rows[3])
        with patch('herdr_turn_review.reader.deepcopy', wraps=deepcopy) as copy:
            update = self.reader.poll(changes_only=True)
        self.assertEqual(copy.call_count, 1)
        self.assertEqual(len(update['report']['turns'][0]['events']), 1)
        self.assertEqual(update['report'], parse_rollout(self.path))

    def test_new_diagnostics_and_unassigned_records_still_publish(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll(changes_only=True)
        self.append(b'invalid json\n')
        self.assertEqual(len(self.reader.poll(changes_only=True)['report']['diagnostics']), 1)
        row = {'type': 'event_msg', 'payload': {'type': 'item_completed',
               'item': {'type': 'UserMessage', 'content': [{'text': 'orphan'}]}}}
        self.append((json.dumps(row) + '\n').encode())
        report = self.reader.poll(changes_only=True)['report']
        self.assertEqual(len(report['diagnostics']), 2)
        self.assertEqual(len(report['unassigned']), 1)

    def test_reset_still_emits_snapshot_in_changes_only_mode(self):
        self.path.write_bytes(FIXTURE.read_bytes())
        self.reader.poll(changes_only=True)
        self.path.write_bytes(b'')
        update = self.reader.poll(changes_only=True)
        self.assertEqual(update['reset'], 'truncated')
        self.assertEqual(update['report']['turns'], [])
        self.assertIsNone(self.reader.poll(changes_only=True)['report'])

    def test_chunked_append_matches_one_shot(self):
        raw = FIXTURE.read_bytes()
        for start in range(0, len(raw), 37):
            self.append(raw[start:start + 37])
            self.reader.poll(changes_only=True)
        self.assertEqual(self.reader.poll()['report'], parse_rollout(self.path))

    def test_watch_process_receives_append_and_stays_quiet_when_idle(self):
        lines = FIXTURE.read_bytes().splitlines(keepends=True)
        self.append(b''.join(lines[:4]))
        process = subprocess.Popen([sys.executable, '-m', 'herdr_turn_review', str(self.path),
                                    '--watch', '--format', 'json', '--interval', '0.01'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'first snapshot timed out')
            first = json.loads(process.stdout.readline())
            self.assertEqual(len(first['report']['turns']), 1)
            self.append(b''.join(lines[4:]))
            self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'append snapshot timed out')
            second = json.loads(process.stdout.readline())
            self.assertEqual(len(second['report']['turns']), 2)
            self.assertEqual(second['report']['turns'][1]['status'], 'completed')
            self.assertFalse(select.select([process.stdout], [], [], 0.05)[0], 'idle snapshot repeated')
            process.send_signal(signal.SIGINT)
            _, errors = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 0, errors.decode())
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()


if __name__ == '__main__':
    unittest.main()
