import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from herdr_turn_review.binding import RolloutLocator
from herdr_turn_review.terminal_binding import TerminalLocator, recent_questions, visible_questions, visible_session_id
from herdr_turn_review.tui import ReviewUI
from tests.helpers import settle
from tests.test_tui import Screen


QUESTION = '请检查生产环境服务配置并解释需要修改的位置'
SECOND = '请继续核对另一个环境的部署配置及差异'
SCREEN = f'› {QUESTION}\n\n• 已完成检查。\n\n› \n'
SESSION = '00000000-0000-4000-8000-000000000001'
OTHER = '00000000-0000-4000-8000-000000000002'


class TerminalBindingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = str(self.root / 'project')

    def log(self, identifier, questions, source='cli'):
        path = self.root / f'rollout-date-{identifier}.jsonl'
        records = [{'type': 'session_meta', 'payload': {'id': identifier, 'cwd': self.project, 'source': source}}]
        for index, question in enumerate(questions):
            records.extend([
                {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': str(index)}},
                {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': str(index),
                 'item': {'type': 'UserMessage', 'content': [{'text': question}]}}},
                {'type': 'event_msg', 'payload': {'type': 'item_completed', 'turn_id': str(index),
                 'item': {'type': 'AgentMessage', 'phase': 'final_answer', 'content': [{'text': f'answer {index}'}]}}},
                {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': str(index)}}])
        path.write_text(''.join(json.dumps(record) + '\n' for record in records))
        return path

    def recover(self, locator=None, screen=SCREEN, force=False):
        with patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': screen}) as call:
            result = (locator or TerminalLocator()).recover('herdr', 'source', self.project, self.root, force)
        self.assertEqual(call.call_args.args[1], ['pane', 'read', 'source', '--source', 'visible', '--format', 'text'])
        return result

    def test_unique_full_question_selects_correct_session_among_same_project_logs(self):
        expected = self.log('correct', [QUESTION, SECOND])
        for index in range(5):
            self.log(f'other-{index}', [f'不同会话的问题内容 {index}'])
        result = self.recover()
        self.assertEqual(result['path'], expected)
        self.assertEqual(result['session_id'], 'correct')

    def test_session_id_in_bottom_statusline_without_visible_history(self):
        for footer in (SESSION, f'{SESSION} · model · /project', f'model · session_id: {SESSION}',
                       f'model · Thread ID: {SESSION}', f'会话 ID：{SESSION}'):
            with self.subTest(footer=footer):
                self.assertEqual(visible_session_id('› \n\n  ' + footer + '\n\n'), SESSION)

    def test_ansi_styled_session_id_and_prompt_are_recognized(self):
        screen = (f'\x1b[38;2;90;90;90m›\x1b[0m \r\n\r\n'
                  f'\x1b[2m{SESSION[:18]}\x1b[0m\x1b[2m{SESSION[18:]}\x1b[0m'
                  ' · \x1b[36mmodel\x1b[0m\r\n')
        self.assertEqual(visible_session_id(screen), SESSION)

    def test_live_layout_id_on_row_51_before_shortcut_hint_on_row_52(self):
        lines = [''] * 52
        lines[0] = '› historical question'
        lines[5] = '› another historical question'
        lines[48] = '› current input'
        lines[50] = f'  model-with-reasoning · /project · task progress · {SESSION}'
        lines[51] = '  Tab to queue · ? for shortcuts'
        self.assertEqual(visible_session_id('\n'.join(lines)), SESSION)

    def test_statusline_with_shortcut_hint_keeps_ambiguity_and_body_guards(self):
        for hint in ('Tab to queue · ? for shortcuts', '? shortcuts', '? 查看快捷键'):
            self.assertEqual(visible_session_id(f'› \nmodel · {SESSION}\n{hint}'), SESSION)
        with self.assertRaisesRegex(ValueError, 'multiple session IDs'):
            visible_session_id(f'› \n{SESSION} · {OTHER}\n? for shortcuts')
        self.assertIsNone(visible_session_id(f'• body {SESSION}\n› draft\nmodel\n? for shortcuts'))
        self.assertIsNone(visible_session_id(f'› \n{SESSION}\nunknown terminal footer'))

    def test_osc_hyperlink_payload_cannot_supply_an_id(self):
        screen = f'› \n\x1b]8;;https://example.com/{SESSION}\x1b\\model\x1b]8;;\x1b\\'
        self.assertIsNone(visible_session_id(screen))
        visible_id = f'› \n\x1b]8;;file:///project\x1b\\{SESSION}\x1b]8;;\x1b\\'
        self.assertEqual(visible_session_id(visible_id), SESSION)

    def test_read_screen_requests_text_without_raw_override_and_cleans_residual_ansi(self):
        raw = f'\x1b[2m›\x1b[0m \n\x1b[2m{SESSION}\x1b[0m'
        with patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': raw}) as call:
            text = TerminalLocator.read_screen('herdr', 'source')
        self.assertEqual(text, f'› \n{SESSION}')
        self.assertNotIn('--raw', call.call_args.args[1])
        self.assertEqual(call.call_args.args[1][-2:], ['--format', 'text'])

    def test_styled_terminal_question_is_compared_as_visible_text(self):
        expected = self.log('correct', [QUESTION])
        screen = f'\x1b[1m›\x1b[0m \x1b[36m{QUESTION}\x1b[0m\n\n• answer\n› \n'
        self.assertEqual(self.recover(screen=screen)['path'], expected)

    def test_uuid_in_body_draft_or_truncated_footer_is_not_an_id(self):
        for screen in (f'• quote {SESSION}\n› \nmodel · /project',
                       f'› {SESSION}\nmodel · /project',
                       f'› draft\n  {SESSION}\nmodel · /project',
                       f'› old question\n• {SESSION}',
                       f'› \n{SESSION[:-5]}…', f'code\n{SESSION}'):
            self.assertIsNone(visible_session_id(screen), screen)
        with self.assertRaisesRegex(ValueError, 'multiple session IDs'):
            visible_session_id(f'› \n{SESSION} · {OTHER}')

    def test_footer_id_bypasses_question_scan_even_without_project(self):
        with patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': f'› \n{SESSION}'}), \
                patch('herdr_turn_review.terminal_binding.discover_sessions') as discovery:
            result = TerminalLocator().recover('herdr', 'source', None, self.root)
        discovery.assert_not_called()
        self.assertEqual(result['session_id'], SESSION)

    def test_footer_id_precedes_process_fallback_loads_history_and_follows_session_switch(self):
        first = self.log(SESSION, [QUESTION, SECOND, '继续'])
        self.log(OTHER, [SECOND])
        screen = {'text': f'\x1b[1m›\x1b[0m \n\x1b[2m{SESSION}\x1b[0m · model · /project\nTab to queue · ? for shortcuts'}
        def host(binary, arguments):
            if arguments == ['agent', 'list']:
                value = {'result': {'agents': [{'pane_id': 'source', 'terminal_id': 'source-terminal',
                         'agent': 'codex', 'cwd': self.project}]}}
                return {'ok': True, 'output': json.dumps(value)}
            if arguments[:2] == ['pane', 'read']:
                self.assertEqual(arguments[2], 'source')
                return {'ok': True, 'output': screen['text']}
            raise AssertionError(f'unexpected command: {arguments}')
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'source'})
        self.addCleanup(ui.close)
        with patch('herdr_turn_review.host.call', side_effect=host), \
                patch('herdr_turn_review.process_binding.recover_session') as processes, \
                patch('herdr_turn_review.terminal_binding.discover_sessions') as discovery:
            settle(ui, 1)
            self.assertEqual(ui.reader.source, first)
            self.assertEqual(len(ui.report['turns']), 3)
            self.assertEqual(ui.binding['session_source'], 'terminal_statusline')
            screen['text'] = f'› \n\x1b[2m{OTHER}\x1b[0m · model\nTab to queue · ? for shortcuts'
            settle(ui, 7)
        self.assertEqual(ui.bound_session_id, OTHER)
        self.assertEqual(len(ui.report['turns']), 1)
        processes.assert_not_called()
        discovery.assert_not_called()

    def test_footer_id_without_log_waits_for_that_id_instead_of_other_history(self):
        self.log('other-history', [QUESTION])
        agent = {'pane_id': 'source', 'terminal_id': None, 'cwd': self.project, 'session_id': None}
        with patch('herdr_turn_review.binding.codex_agent', return_value=agent), \
                patch('herdr_turn_review.host.call', return_value={'ok': True, 'output': SCREEN + SESSION}), \
                patch('herdr_turn_review.process_binding.recover_session') as processes:
            result = RolloutLocator().binding({'binary': 'herdr', 'pane_id': 'source'}, self.root)
        self.assertEqual(result['binding']['session_id'], SESSION)
        self.assertIsNone(result['path'])
        self.assertIn('waiting for its log to be written', result['error'])
        processes.assert_not_called()

    def test_detected_id_is_shown_before_log_exists_and_empty_log_has_distinct_state(self):
        def host(binary, arguments):
            if arguments == ['agent', 'list']:
                return {'ok': True, 'output': json.dumps({'result': {'agents': [
                    {'pane_id': 'source', 'agent': 'codex', 'cwd': self.project}]}})}
            if arguments[:2] == ['pane', 'read']:
                return {'ok': True, 'output': f'› \n\x1b[2m{SESSION}\x1b[0m'}
            raise AssertionError(arguments)
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'source'})
        self.addCleanup(ui.close)
        with patch('herdr_turn_review.host.call', side_effect=host), \
                patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            settle(ui, 1)
            screen = Screen((24, 140))
            ui.draw(screen)
            self.assertIn(SESSION, '\n'.join(screen.writes))
            self.assertIn('No session log', '\n'.join(screen.writes))
            self.log(SESSION, [])
            settle(ui, 7)
            screen = Screen((24, 140))
            ui.draw(screen)
            self.assertIn('No turns yet', '\n'.join(screen.writes))

    def test_duplicate_question_and_subagent_are_not_used_to_guess(self):
        self.log('first', [QUESTION])
        self.log('second', [QUESTION])
        with self.assertRaisesRegex(ValueError, 'multiple logs'):
            self.recover()
        self.log('first', [SECOND])
        self.log('second', [QUESTION], source={'subagent': 'review'})
        with self.assertRaisesRegex(ValueError, 'have not matched'):
            self.recover()

    def test_all_visible_completed_questions_must_match_same_session(self):
        self.log('first', [QUESTION])
        expected = self.log('second', [QUESTION, SECOND])
        screen = SCREEN + f'› {SECOND}\n\n• answer\n'
        self.assertEqual(self.recover(screen=screen)['path'], expected)

    def test_short_truncated_unsubmitted_or_prefix_questions_do_not_match(self):
        for screen in ('› 继续\n\n• answer', '› 输入尚未提交的足够长的一段问题内容',
                       '› 这是已经折叠省略的问题…\n\n• answer'):
            self.assertEqual(visible_questions(screen), [])
        self.log('longer', [QUESTION + '以及回滚方案'])
        with self.assertRaisesRegex(ValueError, 'have not matched'):
            self.recover()

    def test_wrapped_question_normalizes_only_unicode_and_whitespace(self):
        self.log('correct', [QUESTION])
        screen = f'› {QUESTION[:10]}\n  {QUESTION[10:]}\n\n• answer\n'
        self.assertEqual(self.recover(screen=screen)['session_id'], 'correct')

    def test_question_scan_is_limited_to_last_100_turns(self):
        path = self.log('history', [QUESTION] + [f'历史问题 {index}' for index in range(100)])
        identifier, questions = recent_questions(path)
        self.assertEqual(identifier, 'history')
        self.assertEqual(len(questions), 100)
        self.assertNotIn(QUESTION, questions)

    def test_tail_cache_invalidates_on_file_change_or_force(self):
        self.log('correct', [QUESTION])
        locator = TerminalLocator()
        with patch('herdr_turn_review.terminal_binding.recent_questions', wraps=recent_questions) as scan:
            self.recover(locator)
            self.recover(locator)
            self.assertEqual(scan.call_count, 1)
            self.recover(locator, force=True)
            self.assertEqual(scan.call_count, 2)
            self.log('correct', [QUESTION, SECOND])
            self.recover(locator)
            self.assertEqual(scan.call_count, 3)

    def test_missing_native_id_and_process_lock_recovers_multiturn_ui_from_visible_question(self):
        expected = self.log('correct', [QUESTION, SECOND, '继续'])
        self.log('other', ['其他历史会话的完整提问'])
        def host(binary, arguments):
            if arguments == ['agent', 'list']:
                return {'ok': True, 'output': json.dumps({'result': {'agents': [
                    {'pane_id': 'source', 'agent': 'codex', 'cwd': self.project}]}})}
            if arguments[:2] == ['pane', 'read']:
                return {'ok': True, 'output': SCREEN}
            raise AssertionError(arguments)
        ui = ReviewUI(sessions_root=self.root, binding={'binary': 'herdr', 'pane_id': 'source'})
        self.addCleanup(ui.close)
        with patch('herdr_turn_review.host.call', side_effect=host), \
                patch('herdr_turn_review.process_binding.recover_session', side_effect=ValueError('no descriptors')):
            settle(ui, 1)
        self.assertEqual(ui.bound_session_id, 'correct')
        self.assertEqual(ui.reader.source, expected)
        self.assertEqual(len(ui.report['turns']), 3)
        self.assertEqual(ui.binding['session_source'], 'terminal_question')
        self.assertEqual(ui.error, '')


if __name__ == '__main__':
    unittest.main()
