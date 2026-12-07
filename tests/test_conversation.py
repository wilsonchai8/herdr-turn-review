from pathlib import Path
import curses
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from herdr_turn_review import PagedRolloutReader, RolloutReader, parse_rollout
from herdr_turn_review.tui import ReviewUI, conversation_lines
from tests.helpers import settle
from tests.test_history import encode, without_positions
from tests.test_tui import Screen


ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / 'examples/conversation-rollout.jsonl'


def message(text, turn='question-1', phase='final_answer'):
    return {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': turn,
            'item': {'type': 'AgentMessage', 'phase': phase, 'id': f'answer-{turn}',
                     'content': [{'type': 'Text', 'text': text}]}}}


class ConversationTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rollout.jsonl'

    def test_parser_keeps_question_and_final_answer_without_duplicate_sources(self):
        self.path.write_bytes(EXAMPLE.read_bytes() + encode(message('过程提示', phase='commentary')) +
                              encode({'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                                      'content': [{'text': '底层重复消息'}]}}))
        current = parse_rollout(self.path)['turns'][0]
        self.assertEqual(current['inputs'], ['这个插件的用途是什么？'])
        self.assertEqual(len(current['answers']), 1)
        self.assertIn('按 Codex 对话轮次', current['answers'][0])
        self.assertEqual(current['events'], [])

    def test_new_answer_publishes_snapshot_but_commentary_and_repeat_do_not(self):
        rows = EXAMPLE.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(b''.join(rows[:3]))
        reader = RolloutReader(self.path)
        reader.poll(changes_only=True)
        with self.path.open('ab') as stream:
            stream.write(encode(message('正在分析', phase='commentary')))
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('unnecessary snapshot')):
            self.assertIsNone(reader.poll(changes_only=True)['report'])
        with self.path.open('ab') as stream:
            stream.write(rows[3])
        report = reader.poll(changes_only=True)['report']
        self.assertEqual(len(report['turns'][0]['answers']), 1)
        with self.path.open('ab') as stream:
            stream.write(rows[3])
        with patch('herdr_turn_review.reader.deepcopy', side_effect=AssertionError('unnecessary snapshot')):
            self.assertIsNone(reader.poll(changes_only=True)['report'])

    def test_answer_without_phase_uses_active_turn_and_orphans_are_not_guessed(self):
        started = {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': 'active'}}
        fallback = message('没有显式轮次的回答', turn=None, phase=None)
        self.path.write_bytes(encode(fallback) + encode(started) + encode(fallback))
        report = parse_rollout(self.path)
        self.assertEqual(report['turns'][0]['answers'], ['没有显式轮次的回答'])
        self.assertEqual(len(report['unassigned']), 1)

    def test_history_pages_preserve_answers(self):
        raw = EXAMPLE.read_bytes()
        self.path.write_bytes(b''.join(raw.replace(b'question-1', f'question-{i}'.encode()) for i in range(4)))
        reader = PagedRolloutReader(self.path, initial_turns=2, page_turns=1)
        update = reader.poll()
        self.assertEqual(len(update['report']['turns']), 2)
        while update['history']['has_more']:
            update = reader.load_older()
        self.assertEqual(without_positions(update['report']), without_positions(parse_rollout(self.path)))
        self.assertTrue(all(len(t['answers']) == 1 for t in update['report']['turns']))

    def test_no_change_turn_displays_two_panel_conversation_and_scrolls(self):
        ui = ReviewUI(EXAMPLE)
        settle(ui, 1)
        ui.report['turns'][0]['answers'] = ['很长的回答' * 150 + 'ANSWER_END']
        screen = Screen((24, 100))
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
            text = '\n'.join(screen.writes)
            self.assertNotIn('问题与 AI 回答', text)
            self.assertIn('AI Response', text)
            self.assertIn('Question', screen.writes)
            self.assertLess(text.index('Question'), text.index('这个插件的用途是什么？'))
            self.assertLess(text.index('─'), text.index('AI Response'))
            self.assertIn('─', text)
            self.assertIn('这个插件的用途是什么？', text)
            self.assertNotIn('No file changes', text)
            ui.key(9, 24)
            self.assertEqual(ui.focus, 2)
            ui.key(curses.KEY_NPAGE, 24)
            self.assertGreater(ui.scroll, 0)
            ui.scroll = 10000
            ui.draw(screen)
        self.assertIn('ANSWER_END', '\n'.join(screen.writes))
        ui.key(9, 24)
        self.assertEqual(ui.focus, 0)
        ui.close()

    def test_code_changes_continue_to_display_diff(self):
        ui = ReviewUI(ROOT / 'examples/demo-rollout.jsonl')
        self.addCleanup(ui.close)
        settle(ui, 1)
        ui.turn()['answers'] = ['修改完成']
        screen = Screen((24, 100))
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        text = '\n'.join(screen.writes)
        self.assertIn('Code Diff', text)
        self.assertNotIn('问题与 AI 回答', text)
        self.assertIn("+    return '你好'", text)
        question = next((y, x) for y, x, text in screen.cells if text == 'Question')
        prompt = next((y, x) for y, x, text in screen.cells if text == '将问候语改成中文')
        files = next((y, x) for y, x, text in screen.cells if text == 'Files')
        diff = next((y, x) for y, x, text in screen.cells if text == 'Code Diff')
        self.assertEqual(files[0], diff[0])
        self.assertLess(prompt[0], diff[0])
        self.assertNotIn('自动换行', text)
        self.assertFalse(any(x == diff[1] - 1 and y < diff[0] and value == '│'
                             for y, x, value in screen.cells))
        self.assertEqual(question[1], files[1])
        self.assertEqual(prompt[1], files[1])
        self.assertLess(question[0], prompt[0])
        self.assertLess(prompt[0], files[0])
        ui.key(curses.KEY_UP, 24)
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        self.assertIn('新增一个问候函数', screen.writes)
        self.assertNotIn('将问候语改成中文', screen.writes)

    def test_code_question_wraps_and_leaves_files_visible_in_small_windows(self):
        ui = ReviewUI(ROOT / 'examples/demo-rollout.jsonl')
        self.addCleanup(ui.close)
        settle(ui, 1)
        ui.turn()['inputs'] = ['第一行\n第二行', '补充要求' + '长问题' * 150]
        for height, width in [(24, 100), (12, 72)]:
            screen = Screen((height, width))
            with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
                ui.draw(screen)
            heading = next((y, x) for y, x, text in screen.cells if text == 'Files')
            self.assertTrue(any(y > heading[0] and x == heading[1] and 'hello.py' in text
                                for y, x, text in screen.cells))
            self.assertTrue(any(text.endswith('…') for text in screen.writes))
            self.assertTrue(any(text.startswith('第一行') for text in screen.writes))
            if height == 24:
                self.assertIn('第二行', screen.writes)
                self.assertTrue(any('补充要求' in text for text in screen.writes))
            self.assertTrue(all(0 <= y < height and 0 <= x < width for y, x, _ in screen.cells))

    def test_question_spans_both_columns_and_diff_scroll_stays_below_heading(self):
        ui = ReviewUI(ROOT / 'examples/demo-rollout.jsonl')
        self.addCleanup(ui.close)
        settle(ui, 1)
        prompt = '这是一个宽于文件栏但可以在两个栏宽内完整显示的问题'
        ui.turn()['inputs'] = [prompt]
        screen = Screen((24, 120))
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
            self.assertIn(prompt, screen.writes)
            heading_y, diff_x = next((y, x) for y, x, text in screen.cells if text == 'Code Diff')
            self.assertTrue(all(y > heading_y for y, x, _ in screen.cells if x == diff_x and y != heading_y))
            ui.focus = 2
            ui.key(curses.KEY_NPAGE, 24)
            ui.draw(screen)
            self.assertIn(prompt, screen.writes)
            self.assertTrue(all(y > heading_y for y, x, _ in screen.cells if x == diff_x and y != heading_y))
            ui.key(ord('w'), 24)
            ui.draw(screen)
            self.assertNotIn('自动换行', '\n'.join(screen.writes))
            self.assertIn('Code Diff · [ ] pan', screen.writes)

    def test_code_turn_without_question_has_placeholder_above_files(self):
        ui = ReviewUI(ROOT / 'examples/demo-rollout.jsonl')
        self.addCleanup(ui.close)
        settle(ui, 1)
        ui.turn()['inputs'] = []
        screen = Screen()
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        self.assertIn('(No question recorded)', screen.writes)
        self.assertIn('Files', screen.writes)

    def test_running_and_interrupted_answers_have_explicit_placeholders(self):
        current = {'inputs': [], 'answers': [], 'status': 'running'}
        self.assertIn('AI is responding', '\n'.join(t for t, _ in conversation_lines(current)))
        current['status'] = 'aborted'
        self.assertIn('Turn interrupted', '\n'.join(t for t, _ in conversation_lines(current)))

    def test_terminal_text_output_includes_answer(self):
        result = subprocess.run([sys.executable, '-m', 'herdr_turn_review', str(EXAMPLE)],
                                capture_output=True, text=True, check=True)
        self.assertIn('这个插件的用途是什么？', result.stdout)
        self.assertIn('AI 回答:', result.stdout)


if __name__ == '__main__':
    unittest.main()
