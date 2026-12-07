import curses
from io import BytesIO
import json
from pathlib import Path
import tempfile
from contextlib import contextmanager
from threading import Event
import unittest
from unittest.mock import patch
from copy import deepcopy

from herdr_turn_review import PagedRolloutReader, parse_rollout
from herdr_turn_review.history import reverse_lines
from herdr_turn_review.tui import ReviewUI
from tests.helpers import settle


def encode(record):
    return (json.dumps(record, ensure_ascii=False) + '\n').encode()


def turn(number):
    identifier = f'turn-{number}'
    records = [
        {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': identifier}},
        {'type': 'turn_context', 'payload': {'turn_id': identifier, 'cwd': '/project'}},
        {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': identifier,
         'item': {'type': 'UserMessage', 'content': [{'text': f'修改 {number}'}]}}},
        {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': identifier,
         'item': {'type': 'FileChange', 'id': f'call-{number}', 'status': 'completed',
                  'changes': {'example.py': {'type': 'update', 'unified_diff': '@@ -1 +1 @@\n-old\n+new\n'}}}}},
        {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': identifier}},
    ]
    return b''.join(encode(record) for record in records)


def log(count):
    meta = encode({'type': 'session_meta', 'payload': {'id': 'paged-demo', 'cwd': '/project', 'cli_version': 'test'}})
    return meta + b''.join(turn(index) for index in range(count))


def without_positions(report):
    # 全量和分段来源定位分别使用绝对行号、字节偏移；比较业务内容。
    report = json.loads(json.dumps(report))
    for current in report['turns']:
        for event in current['events']:
            event.pop('line', None)
            event.pop('offset', None)
    for item in report['diagnostics'] + report['unassigned']:
        item.pop('line', None)
        item.pop('offset', None)
    return report


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rollout.jsonl'

    def test_initial_tail_100_and_older_50_without_duplicates(self):
        self.path.write_bytes(log(230))
        reader = PagedRolloutReader(self.path)
        first = reader.poll()
        self.assertEqual(len(first['report']['turns']), 100)
        self.assertEqual(first['report']['turns'][0]['id'], 'turn-130')
        self.assertEqual(first['report']['session']['id'], 'paged-demo')
        self.assertLess(first['bytes_read'], self.path.stat().st_size)
        self.assertEqual(first['report']['turns'][0]['events'][0]['operations'][0]['resolved_path'], '/project/example.py')
        self.assertEqual(reader.load_older()['loaded_older'], 50)
        self.assertEqual(reader.load_older()['loaded_older'], 50)
        final = reader.load_older()
        self.assertEqual(final['loaded_older'], 30)
        self.assertFalse(final['history']['has_more'])
        self.assertEqual(without_positions(final['report']), without_positions(parse_rollout(self.path)))
        self.assertEqual(reader.load_older()['loaded_older'], 0)

    @staticmethod
    def file_event(number):
        return next(json.loads(row) for row in turn(number).splitlines()
                    if json.loads(row)['payload'].get('item', {}).get('type') == 'FileChange')

    def test_old_duplicate_file_event_does_not_enter_tail_page(self):
        self.path.write_bytes(log(180) + encode(self.file_event(0)))
        reader = PagedRolloutReader(self.path)
        update = reader.poll()
        self.assertEqual([t['id'] for t in update['report']['turns']], [f'turn-{i}' for i in range(80, 180)])
        self.assertNotIn('turn-0', reader.parser.turns)
        self.assertGreater(update['history']['start_offset'], 0)

    def test_deferred_old_results_reappear_when_their_history_is_loaded(self):
        late_file = self.file_event(0)
        late_file['payload']['item']['id'] = 'late-call'
        late_file['payload']['item']['changes']['example.py']['unified_diff'] = '@@ -2 +2 @@\n-before\n+after\n'
        late = [self.file_event(0), late_file,
                {'type': 'event_msg', 'payload': {'type': 'turn_aborted', 'turn_id': 'turn-0'}},
                {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'turn-0',
                 'item': {'type': 'AgentMessage', 'phase': 'final_answer', 'content': [{'text': 'late answer'}]}}}]
        self.path.write_bytes(log(180) + b''.join(encode(record) for record in late))
        reader = PagedRolloutReader(self.path)
        update = reader.poll()
        self.assertEqual(len(update['report']['turns']), 100)
        update = reader.load_older()
        self.assertEqual(update['loaded_older'], 50)
        self.assertNotIn('turn-0', reader.parser.turns)
        update = reader.load_older()
        self.assertEqual(update['loaded_older'], 30)
        self.assertEqual(update['report']['turns'][-1]['id'], 'turn-179')
        old = reader.parser.turns['turn-0']
        self.assertEqual(len(old['events']), 2)
        self.assertEqual(old['status'], 'aborted')
        self.assertEqual(old['answers'], ['late answer'])
        self.assertEqual(without_positions(update['report']), without_positions(parse_rollout(self.path)))

    def test_live_old_event_avoids_snapshot_and_new_turn_stays_latest(self):
        self.path.write_bytes(log(180))
        reader = PagedRolloutReader(self.path)
        reader.poll()
        with self.path.open('ab') as stream:
            stream.write(encode(self.file_event(0)))
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('old event copied history')):
            update = reader.poll(changes_only=True)
        self.assertIsNone(update['report'])
        self.assertEqual(update['history']['loaded_turns'], 100)
        with self.path.open('ab') as stream:
            stream.write(turn(180))
        update = reader.poll(changes_only=True)
        self.assertEqual(len(update['report']['turns']), 101)
        self.assertEqual(update['report']['turns'][-1]['id'], 'turn-180')
        while update['history']['has_more']:
            update = reader.load_older()
        self.assertEqual(without_positions(update['report']), without_positions(parse_rollout(self.path)))

    def test_late_event_for_loaded_turn_updates_without_reordering(self):
        self.path.write_bytes(log(180))
        reader = PagedRolloutReader(self.path)
        reader.poll()
        event = self.file_event(100)
        event['payload']['item']['id'] = 'late-loaded-call'
        with self.path.open('ab') as stream:
            stream.write(encode(event))
        update = reader.poll(changes_only=True)
        self.assertEqual(len(update['report']['turns']), 100)
        self.assertEqual(update['report']['turns'][-1]['id'], 'turn-179')
        self.assertEqual(len(reader.parser.turns['turn-100']['events']), 2)

    def test_context_only_turns_do_not_admit_old_completion_into_page(self):
        rows = [json.loads(row) for row in log(180).splitlines()]
        rows = [row for row in rows if row.get('payload', {}).get('type') != 'task_started']
        rows.append({'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 'turn-0'}})
        self.path.write_bytes(b''.join(encode(row) for row in rows))
        reader = PagedRolloutReader(self.path)
        update = reader.poll()
        self.assertEqual([t['id'] for t in update['report']['turns']], [f'turn-{i}' for i in range(80, 180)])
        while update['history']['has_more']:
            update = reader.load_older()
        self.assertEqual(without_positions(update['report']), without_positions(parse_rollout(self.path)))

    def test_review_turn_without_task_started_still_counts_as_a_new_turn(self):
        review = [
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'review-turn',
             'item': {'type': 'EnteredReviewMode'}}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'review-turn',
             'item': {'type': 'ExitedReviewMode'}}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'review-turn',
             'item': {'type': 'AgentMessage', 'phase': 'final_answer', 'content': [{'text': 'review answer'}]}}},
            {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 'review-turn'}}]
        self.path.write_bytes(log(180) + b''.join(encode(record) for record in review))
        reader = PagedRolloutReader(self.path)
        update = reader.poll()
        self.assertEqual(len(update['report']['turns']), 100)
        self.assertEqual(update['report']['turns'][0]['id'], 'turn-81')
        self.assertEqual(update['report']['turns'][-1]['id'], 'review-turn')
        self.assertEqual(reader.parser.turns['review-turn']['answers'], ['review answer'])
        while update['history']['has_more']:
            update = reader.load_older()
        self.assertEqual(without_positions(update['report']), without_positions(parse_rollout(self.path)))

    def test_message_before_its_new_turn_start_is_replayed_once(self):
        self.path.write_bytes(log(180))
        reader = PagedRolloutReader(self.path)
        reader.poll()
        message = {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': 'turn-180',
                   'item': {'type': 'UserMessage', 'content': [{'text': 'new question before start'}]}}}
        with self.path.open('ab') as stream:
            stream.write(encode(message))
        self.assertIsNone(reader.poll(changes_only=True)['report'])
        with self.path.open('ab') as stream:
            stream.write(turn(180))
        update = reader.poll(changes_only=True)
        self.assertEqual(update['report']['turns'][-1]['id'], 'turn-180')
        self.assertEqual(reader.parser.turns['turn-180']['inputs'], ['new question before start', '修改 180'])
        self.assertIsNone(reader.poll(changes_only=True)['report'])

    def test_file_replacement_clears_deferred_old_events(self):
        self.path.write_bytes(log(180) + encode(self.file_event(0)))
        reader = PagedRolloutReader(self.path)
        reader.poll()
        replacement = self.path.with_suffix('.new')
        replacement.write_bytes(log(3).replace(b'paged-demo', b'next-session'))
        replacement.replace(self.path)
        update = reader.poll()
        self.assertEqual(update['reset'], 'replaced')
        self.assertEqual(len(update['report']['turns']), 3)
        self.assertEqual(update['report']['diagnostics'], [])
        self.assertEqual(len(reader.parser.turns['turn-0']['events']), 1)

    def test_ui_follow_does_not_jump_to_old_turn_after_replayed_file_event(self):
        self.path.write_bytes(log(180))
        ui = ReviewUI(self.path)
        self.addCleanup(ui.close)
        settle(ui, 1)
        with self.path.open('ab') as stream:
            stream.write(encode(self.file_event(0)))
        settle(ui, 3)
        self.assertTrue(ui.follow)
        self.assertEqual(ui.turn()['id'], 'turn-179')
        self.assertEqual(ui.history['loaded_turns'], 100)

    def test_small_log_and_empty_log(self):
        self.path.write_bytes(log(3))
        reader = PagedRolloutReader(self.path)
        update = reader.poll()
        self.assertFalse(update['history']['has_more'])
        self.assertEqual(len(update['report']['turns']), 3)
        self.path.write_bytes(b'')
        update = reader.poll()
        self.assertEqual(update['report']['turns'], [])
        self.assertEqual(update['reset'], 'truncated')

    def test_append_after_prepend_keeps_all_events_once(self):
        self.path.write_bytes(log(180))
        reader = PagedRolloutReader(self.path)
        reader.poll()
        reader.load_older()
        with self.path.open('ab') as stream:
            stream.write(turn(180))
        update = reader.poll()
        self.assertEqual(len(update['report']['turns']), 151)
        self.assertEqual(update['report']['turns'][-1]['id'], 'turn-180')
        self.assertEqual(reader.poll(changes_only=True)['report'], None)
        final = reader.load_older()
        self.assertEqual(without_positions(final['report']), without_positions(parse_rollout(self.path)))

    def test_replacement_during_history_request_resets_old_pages(self):
        self.path.write_bytes(log(180))
        reader = PagedRolloutReader(self.path)
        reader.poll()
        replacement = self.path.with_suffix('.new')
        replacement.write_bytes(log(4).replace(b'paged-demo', b'new-session'))
        replacement.replace(self.path)
        update = reader.load_older()
        self.assertEqual(update['reset'], 'replaced')
        self.assertEqual(update['report']['session']['id'], 'new-session')
        self.assertEqual(len(update['report']['turns']), 4)

    def test_partial_tail_waits_for_newline_with_valid_offsets(self):
        row = encode({'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': 'pending'}})
        self.path.write_bytes(log(120) + row[:-1])
        reader = PagedRolloutReader(self.path)
        update = reader.poll()
        self.assertEqual(len(update['report']['turns']), 100)
        self.assertGreater(update['pending_bytes'], 0)
        with self.path.open('ab') as stream:
            stream.write(b'\n')
        update = reader.poll()
        self.assertEqual(update['report']['turns'][-1]['id'], 'pending')
        event = update['report']['turns'][0]['events'][0]
        raw = self.path.read_bytes()[event['offset']:].split(b'\n', 1)[0]
        self.assertEqual(json.loads(raw)['payload']['item']['id'], event['item_id'])

    def test_reverse_iterator_handles_large_unicode_records_and_empty_lines(self):
        rows = ['中文' * 40000, '', 'last']
        raw = ('\n'.join(rows) + '\n').encode()
        found = list(reverse_lines(BytesIO(raw), len(raw)))
        self.assertEqual([item[2].decode() for item in found], rows[::-1])
        self.assertTrue(all(raw[start:end].rstrip(b'\n') == line for start, end, line in found))

    def test_ui_up_loads_page_and_preserves_navigation_anchor(self):
        self.path.write_bytes(log(180))
        ui = ReviewUI(self.path)
        settle(ui, 1)
        self.assertEqual(ui.turn()['id'], 'turn-179')
        self.assertEqual(ui.history['loaded_turns'], 100)
        ui.follow = False
        ui.turn_index = 0
        ui.key(curses.KEY_UP, 24)
        settle(ui, 3)
        self.assertEqual(ui.history['loaded_turns'], 150)
        self.assertEqual(ui.turn()['id'], 'turn-79')
        ui.key(ord('f'), 24)
        settle(ui, 5)
        self.assertEqual(ui.turn()['id'], 'turn-179')

    @contextmanager
    def delayed_page(self):
        self.path.write_bytes(log(180))
        ui = ReviewUI(self.path)
        self.addCleanup(ui.close)
        settle(ui, 1)
        ui.turn_index = 0
        ui.key(curses.KEY_UP, 24)
        entered, release = Event(), Event()
        original = ui.reader.load_older

        def delayed():
            entered.set()
            if not release.wait(3):
                raise AssertionError('history test did not release worker')
            return original()

        with patch.object(ui.reader, 'load_older', side_effect=delayed):
            ui.refresh(3)
            try:
                self.assertTrue(entered.wait(1))
                yield ui
            finally:
                release.set()
                ui._history_task.thread.join(timeout=2)
                self.assertFalse(ui._history_task.thread.is_alive())
        ui.refresh(3.1)

    def test_moving_selection_during_page_load_cancels_old_step(self):
        with self.delayed_page() as ui:
            ui.key(curses.KEY_DOWN, 24)
            self.assertEqual(ui.turn()['id'], 'turn-81')
        self.assertEqual(ui.history['loaded_turns'], 150)
        self.assertEqual(ui.turn()['id'], 'turn-81')

    def test_moving_away_and_back_during_page_load_keeps_new_selection(self):
        with self.delayed_page() as ui:
            ui.key(curses.KEY_DOWN, 24)
            ui.key(curses.KEY_UP, 24)
            self.assertEqual(ui.turn()['id'], 'turn-80')
        self.assertEqual(ui.turn()['id'], 'turn-80')

    def test_enabling_follow_during_page_load_prefers_latest_turn(self):
        with self.delayed_page() as ui:
            ui.key(ord('f'), 24)
            with self.path.open('ab') as stream:
                stream.write(turn(180))
        self.assertTrue(ui.follow)
        self.assertEqual(ui.turn()['id'], 'turn-180')

    def test_idle_updates_do_not_move_history_selection(self):
        self.path.write_bytes(log(180))
        ui = ReviewUI(self.path)
        settle(ui, 1)
        ui.follow = False
        ui.turn_index = 10
        selected = ui.turn()['id']
        with self.path.open('ab') as stream:
            stream.write(turn(180))
        settle(ui, 3)
        self.assertEqual(ui.turn()['id'], selected)
        ui._older_step = 0
        settle(ui, 5)
        self.assertEqual(ui.turn()['id'], selected)
        self.assertEqual(ui.history['loaded_turns'], 151)

    def test_late_reader_result_cannot_replace_new_session(self):
        self.path.write_bytes(log(180))
        ui = ReviewUI(self.path)
        ui.open(self.path)
        old_version = ui._reader_version
        other = self.path.with_suffix('.other')
        other.write_bytes(log(2))
        ui.open(other)
        ui._history_task.results.put({'key': old_version, 'error': None, 'value': {'stale': True}})
        ui._history_task.close()
        ui.refresh(1)
        self.assertEqual(ui.reader.source, other)
        self.assertIsNone(ui.report)

    def test_initial_load_does_not_decode_unrequested_history(self):
        records = [json.loads(row) for row in log(237).splitlines()]
        for record in records:
            identifier = record.get('payload', {}).get('turn_id', '')
            if identifier.startswith('turn-') and int(identifier[5:]) < 137:
                record['unrequested_history'] = True
        self.path.write_bytes(b''.join(encode(record) for record in records))
        original = json.loads

        def checked(raw):
            record = original(raw)
            if isinstance(record, dict) and record.get('unrequested_history'):
                raise AssertionError('decoded history outside the requested tail')
            return record

        with patch('herdr_turn_review.history.json.loads', side_effect=checked):
            first = PagedRolloutReader(self.path).poll()
        self.assertEqual(len(first['report']['turns']), 100)
        self.assertEqual(first['report']['turns'][0]['id'], 'turn-137')
        self.assertNotIn('total_turns', first['history'])
        self.assertFalse(any('number' in turn for turn in first['report']['turns']))

    def test_nonturn_event_ids_do_not_change_page_boundaries(self):
        self.path.write_bytes(log(237) + b''.join(encode({
            'type': 'event_msg', 'payload': {'type': 'token_count', 'turn_id': f'noise-{i}'}})
            for i in range(100)))
        first = PagedRolloutReader(self.path).poll()
        self.assertEqual(len(first['report']['turns']), 100)
        self.assertEqual(first['report']['turns'][0]['id'], 'turn-137')

    def test_ui_only_shows_loaded_count(self):
        from tests.test_tui import Screen
        self.path.write_bytes(log(237))
        ui = ReviewUI(self.path)
        settle(ui, 1)
        ui.follow = False
        ui.turn_index = 0
        screen = Screen((24, 120))
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        text = '\n'.join(screen.writes)
        self.assertIn('Loaded 100 turns', text)
        self.assertNotIn('共237轮', text)
        self.assertNotIn('第138', text)

    def test_prepended_history_does_not_copy_again_for_irrelevant_append(self):
        self.path.write_bytes(log(230))
        reader = PagedRolloutReader(self.path)
        reader.poll(changes_only=True)
        page = reader.load_older()
        self.assertEqual(page['history']['loaded_turns'], 150)
        with self.path.open('ab') as stream:
            stream.write(encode({'type': 'event_msg', 'payload': {'type': 'token_count'}}))
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('unexpected snapshot copy')):
            self.assertIsNone(reader.poll(changes_only=True)['report'])
        with self.path.open('ab') as stream:
            stream.write(turn(230))
        with patch('herdr_turn_review.reader.deepcopy', wraps=deepcopy) as copy:
            update = reader.poll(changes_only=True)
        self.assertEqual(copy.call_count, 1)
        self.assertEqual(update['history']['loaded_turns'], 151)
        self.assertEqual(update['report']['turns'][-1]['id'], 'turn-230')


if __name__ == '__main__':
    unittest.main()
