import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from herdr_turn_review import parse_rollout


def event(kind, turn='t1', **fields):
    return {'type': 'event_msg', 'payload': {'type': kind, 'turn_id': turn, **fields}}


def change(identifier='c1', turn='t1', status='completed', **fields):
    item = {'type': 'FileChange', 'id': identifier, 'status': status,
            'changes': {'main.py': {'type': 'update', 'unified_diff': '@@ -1 +1 @@\n-old\n+new\n', 'move_path': None}}, **fields}
    return event('item_completed', turn, item=item)


class ParserTest(unittest.TestCase):
    def parse(self, records, tail=b''):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rollout.jsonl'
            path.write_bytes(b''.join((json.dumps(r) + '\n').encode() for r in records) + tail)
            return parse_rollout(path)

    def test_turns_order_and_command_exclusion(self):
        report = self.parse([
            {'type': 'session_meta', 'payload': {'id': 's1', 'cwd': '/project', 'cli_version': 'test'}},
            event('task_started'),
            event('item_completed', item={'type': 'UserMessage', 'content': [{'type': 'text', 'text': '修改代码'}]}),
            change(),
            event('item_completed', item={'type': 'CommandExecution', 'command': 'touch ignored'}),
            {'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'name': 'apply_patch', 'input': 'ignored'}},
            change('c2'),
            event('task_complete'),
            event('task_started', 't2'),
            change('exec-example', 't2'),
            event('turn_aborted', 't2'),
        ])
        first, second = report['turns']
        self.assertEqual(first['status'], 'completed')
        self.assertEqual(first['inputs'], ['修改代码'])
        self.assertEqual([e['item_id'] for e in first['events']], ['c1', 'c2'])
        self.assertEqual(first['events'][0]['operations'][0]['resolved_path'], '/project/main.py')
        self.assertEqual(second['status'], 'aborted')
        self.assertEqual(second['events'][0]['item_id'], 'exec-example')

    def test_duplicates_and_failed_attempts(self):
        report = self.parse([
            change(status='failed'), change(), change(),
            change('c2', stderr='failed'),
            change('c3', stdout='apply_patch verification failed'),
            change('c4', status='unknown'),
            change('c1', turn='t2'),
        ])
        self.assertEqual([len(t['events']) for t in report['turns']], [1, 1])
        kinds = [d['kind'] for d in report['diagnostics']]
        self.assertEqual(kinds.count('unconfirmed_file_change'), 4)
        self.assertEqual(kinds.count('duplicate_file_change'), 1)

    def test_single_side_diff_and_move(self):
        report = self.parse([change(changes={
            '/example/new': {'type': 'add', 'content': '你好\n末行'},
            '/example/old': {'type': 'delete', 'content': 'old\n'},
            '/example/empty': {'type': 'add', 'content': ''},
            '/example/source': {'type': 'update', 'unified_diff': '', 'move_path': '/example/dest'},
        })])
        ops = report['turns'][0]['events'][0]['operations']
        self.assertIn('@@ -0,0 +1,2 @@', ops[0]['diff'])
        self.assertIn('\\ No newline at end of file', ops[0]['diff'])
        self.assertIn('@@ -1,1 +0,0 @@', ops[1]['diff'])
        self.assertNotIn('@@', ops[2]['diff'])
        self.assertEqual(ops[3]['resolved_move_path'], '/example/dest')

    def test_explicit_ownership_context_and_unassigned(self):
        report = self.parse([
            change(turn=None), event('task_started'),
            {'type': 'turn_context', 'payload': {'turn_id': 't1', 'cwd': '/round'}},
            change('context', turn=None), change('other', turn='t2'),
            change('active', turn=None), event('task_complete'), change('orphan', turn=None),
        ])
        self.assertEqual(len(report['unassigned']), 2)
        self.assertEqual([e['item_id'] for e in report['turns'][0]['events']], ['context', 'active'])
        self.assertEqual(report['turns'][0]['events'][0]['operations'][0]['resolved_path'], '/round/main.py')
        self.assertEqual(report['turns'][1]['id'], 't2')
        self.assertEqual(report['turns'][1]['status'], 'unknown')

    def test_bad_records_partial_tail_and_unknown_operations(self):
        report = self.parse([
            [],
            change(changes={'x': {'type': 'future', 'content': 'x'}}),
            change('good'),
        ], b'not json\n{"unfinished":')
        kinds = [d['kind'] for d in report['diagnostics']]
        self.assertEqual(kinds.count('invalid_json_record'), 2)
        self.assertIn('unsupported_operation', kinds)
        self.assertIn('incomplete_tail', kinds)
        self.assertEqual(len(report['turns'][0]['events']), 1)

    def test_cli_json_and_missing_turn(self):
        fixture = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'
        result = subprocess.run([sys.executable, '-m', 'herdr_turn_review', str(fixture), '--format', 'json'],
                                capture_output=True, text=True, check=True)
        self.assertEqual(len(json.loads(result.stdout)['turns']), 2)
        missing = subprocess.run([sys.executable, '-m', 'herdr_turn_review', str(fixture), '--turn', 'missing'],
                                 capture_output=True, text=True)
        self.assertEqual(missing.returncode, 2)


if __name__ == '__main__':
    unittest.main()
