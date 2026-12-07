import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location('probe', Path(__file__).parents[1] / 'scripts/inspect_rollout.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class InspectionTest(unittest.TestCase):
    def test_structured_changes_ignore_commands_and_tolerate_bad_tail(self):
        records = [
            {'type': 'session_meta', 'payload': {'cli_version': 'test'}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 't1', 'item': {
                'type': 'FileChange', 'status': 'completed', 'changes': {
                    '/example/a': {'type': 'update', 'unified_diff': 'private diff', 'move_path': None},
                    '/example/b': {'type': 'add', 'content': 'private content'},
                    '/example/c': {'type': 'delete', 'content': 'private content'},
                }}}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                'type': 'CommandExecution', 'command': 'touch ignored'}}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sample.jsonl'
            path.write_bytes((''.join(json.dumps(r) + '\n' for r in records) + 'invalid\n' + '{"partial":').encode())
            report = probe.inspect([path])
        self.assertEqual(report['records']['file_change_events'], 1)
        self.assertEqual(sum(report['change_shapes'].values()), 3)
        self.assertEqual(report['records']['unterminated_lines'], 1)
        self.assertEqual(report['issues'][0]['line'], 4)
        self.assertNotIn('private', json.dumps(report))


if __name__ == '__main__':
    unittest.main()
