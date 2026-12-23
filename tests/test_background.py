from pathlib import Path
from threading import Event
from time import perf_counter
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import settle

from herdr_turn_review.background import BackgroundTask
from herdr_turn_review.binding import RolloutLocator, find_rollout
from herdr_turn_review.tui import ReviewUI


FIXTURE = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'


class BackgroundTest(unittest.TestCase):
    def test_slow_host_does_not_block_keys_and_queries_do_not_overlap(self):
        entered, release = Event(), Event()

        def slow(*args):
            entered.set()
            release.wait(3)
            raise ValueError('host timeout')

        ui = ReviewUI(binding={'binary': 'herdr', 'pane_id': 'source'})
        try:
            with patch('herdr_turn_review.binding.codex_agent', side_effect=slow) as query:
                start = perf_counter()
                ui.refresh(1)
                self.assertLess(perf_counter() - start, 0.3)
                self.assertTrue(entered.wait(1))
                ui.refresh(10)
                ui.key(ord('w'), 24)
                self.assertFalse(ui.wrap)
                self.assertFalse(ui.key(ord('q'), 24))
                self.assertEqual(query.call_count, 1)
                release.set()
                ui._source_task.thread.join(2)
                ui.refresh(10.1)
                self.assertIn('host timeout', ui.error)
        finally:
            release.set()
            ui._source_task.close()
            if ui._source_task.thread:
                ui._source_task.thread.join(2)

    def test_stale_source_result_is_discarded(self):
        ui = ReviewUI(binding={'binary': 'herdr', 'pane_id': 'old'})
        old_key = ui._source_key()
        ui.binding['pane_id'] = 'new'
        ui._source_task.results.put({'key': old_key, 'value': {
            'binding': {'pane_id': 'old', 'terminal_id': None, 'cwd': None, 'session_id': 'demo-session'},
            'path': FIXTURE, 'error': ''}, 'error': None})
        ui._source_task.close()
        ui.refresh(1)
        self.assertIsNone(ui.reader)
        self.assertEqual(ui.binding['pane_id'], 'new')

    def test_discovery_scan_runs_in_background(self):
        entered, release = Event(), Event()

        def slow(*args):
            entered.set()
            release.wait(3)
            return [{'id': 'demo-session', 'path': FIXTURE}]

        ui = ReviewUI()
        try:
            # 独立浏览会同时扫描 Claude Code 日志目录；测试不读取本机真实会话。
            with tempfile.TemporaryDirectory() as folder, \
                    patch.dict('os.environ', {'CLAUDE_CONFIG_DIR': folder}), \
                    patch('herdr_turn_review.tui.discover_sessions', side_effect=slow):
                ui.refresh(1)
                self.assertTrue(entered.wait(1))
                self.assertIsNone(ui.reader)
                self.assertTrue(ui.key(9, 24))
                release.set()
                ui._source_task.thread.join(2)
                settle(ui, 1.1)
                self.assertEqual(ui.report['session']['id'], 'demo-session')
        finally:
            release.set()
            ui._source_task.close()
            if ui._source_task.thread:
                ui._source_task.thread.join(2)

    def test_closing_task_does_not_wait_or_deliver_late_result(self):
        entered, release = Event(), Event()
        job = BackgroundTask()

        def slow():
            entered.set()
            release.wait(3)
            return 'late result'

        try:
            job.start('source', slow)
            self.assertTrue(entered.wait(1))
            start = perf_counter()
            job.close()
            self.assertLess(perf_counter() - start, 0.2)
            self.assertFalse(job.start('other', lambda: None))
            release.set()
            job.thread.join(2)
            self.assertIsNone(job.take())
        finally:
            release.set()
            job.thread.join(2)

    def test_cache_skips_rescan_and_relocates_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'rollout-date-demo-session.jsonl'
            source.write_bytes(FIXTURE.read_bytes())
            locator = RolloutLocator()
            with patch('herdr_turn_review.binding.find_rollout', wraps=find_rollout) as scan:
                self.assertEqual(locator.resolve('demo-session', root), source)
                self.assertEqual(locator.resolve('demo-session', root), source)
                self.assertEqual(scan.call_count, 1)
                moved = root / 'moved' / source.name
                moved.parent.mkdir()
                source.rename(moved)
                self.assertEqual(locator.resolve('demo-session', root), moved)
                self.assertEqual(scan.call_count, 2)

    def test_cache_validates_metadata_and_force_refresh_detects_duplicates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'rollout-date-demo-session.jsonl'
            source.write_bytes(FIXTURE.read_bytes())
            locator = RolloutLocator()
            locator.resolve('demo-session', root)
            duplicate = root / 'copy' / source.name
            duplicate.parent.mkdir()
            duplicate.write_bytes(source.read_bytes())
            with self.assertRaisesRegex(ValueError, 'multiple logs'):
                locator.resolve('demo-session', root, force=True)
            duplicate.unlink()
            locator.resolve('demo-session', root)
            source.write_bytes(source.read_bytes().replace(b'demo-session', b'wrong-session'))
            with self.assertRaisesRegex(ValueError, 'waiting for its log'):
                locator.resolve('demo-session', root)


if __name__ == '__main__':
    unittest.main()
