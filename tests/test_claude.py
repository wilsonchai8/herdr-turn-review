import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import settle
from tests.test_binding import agents
from tests.test_tui import Screen

from herdr_turn_review import PagedRolloutReader, parse_session
from herdr_turn_review.binding import RolloutLocator, find_rollout
from herdr_turn_review.claude import (ClaudeReader, claude_sessions, is_interrupt, is_prompt, log_agent,
                                      parse_claude, reader_for, registry_session, visible_notes, visible_questions)
from herdr_turn_review.parser import parse_rollout
from herdr_turn_review.process_binding import recover_session
from herdr_turn_review.tui import ReviewUI, discover_project_sessions

CODEX = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'
FIXTURE = Path(__file__).parents[1] / 'examples/demo-claude.jsonl'
SESSION = '11111111-2222-4333-8444-555555555555'
PROJECT = '/example/project'


def rows(path=FIXTURE):
    return [json.loads(line) for line in path.read_text().splitlines()]


def write(path, records):
    path.write_text(''.join(json.dumps(record) + '\n' for record in records))


def prompt(index, parent=None):
    return {'type': 'user', 'uuid': f'turn-{index}', 'parentUuid': parent, 'sessionId': SESSION, 'cwd': PROJECT,
            'message': {'role': 'user', 'content': f'Question number {index} for the synthetic session'}}


def answer(index, stop='end_turn'):
    return {'type': 'assistant', 'uuid': f'answer-{index}', 'parentUuid': f'turn-{index}', 'sessionId': SESSION,
            'cwd': PROJECT, 'message': {'id': f'message-{index}', 'role': 'assistant', 'stop_reason': stop,
                                        'content': [{'type': 'text', 'text': f'Answer number {index}'}]}}


def without_positions(report):
    turns = [{**turn, 'events': [{k: v for k, v in event.items() if k != 'offset'} for event in turn['events']]}
            for turn in report['turns']]
    return {**report, 'turns': turns}


def claude_agents(identifier=SESSION, pane='claude-pane', native=True):
    value = {'agent': 'claude', 'agent_session': {'agent': 'claude', 'value': identifier}} if native else {'agent': 'claude'}
    return {'ok': True, 'output': json.dumps({'result': {'agents': [
        {**value, 'pane_id': pane, 'terminal_id': 'terminal-claude', 'cwd': PROJECT}]}})}


class ClaudeParserTest(unittest.TestCase):
    def test_example_turns_match_codex_report_shape(self):
        report = parse_session(FIXTURE)
        self.assertEqual(report['session'], {'id': SESSION, 'cwd': PROJECT, 'version': '2.1.353'})
        self.assertEqual([(turn['id'], turn['status'], len(turn['events'])) for turn in report['turns']],
                         [('t1', 'completed', 1), ('t2', 'completed', 1), ('t3', 'completed', 0), ('t4', 'aborted', 0)])
        self.assertEqual(report['turns'][1]['inputs'], ['Make the greeting configurable and run the tests'])
        self.assertEqual(report['turns'][2]['answers'], ['It defines greet(), which returns a greeting for the given name.'])
        self.assertEqual((report['diagnostics'], report['unassigned']), ([], []))

    def test_write_create_and_edit_update_produce_diffs(self):
        report = parse_claude(FIXTURE)
        created, updated = report['turns'][0]['events'][0], report['turns'][1]['events'][0]
        self.assertEqual((created['item_id'], created['line']), ('call-1', None))
        operation = created['operations'][0]
        self.assertEqual((operation['type'], operation['resolved_path'], operation['move_path']),
                         ('add', PROJECT + '/greeting.py', None))
        self.assertEqual(operation['content'], 'def greet():\n    return "hello"\n')
        self.assertIn('@@ -0,0 +1,2 @@\n+def greet():\n', operation['diff'])
        operation = updated['operations'][0]
        self.assertEqual(operation['type'], 'update')
        self.assertEqual(operation['diff'], f'--- {PROJECT}/greeting.py\n+++ {PROJECT}/greeting.py\n'
                         '@@ -1,2 +1,2 @@\n def greet():\n-    return "hello"\n+    return f"hello {name}"\n')
        # Bash 调用和被中断的修改不计入文件变更。
        self.assertEqual(sum(len(turn['events']) for turn in report['turns']), 2)

    def test_commentary_before_tool_call_is_not_the_final_answer(self):
        report = parse_claude(FIXTURE)
        self.assertEqual(report['turns'][1]['answers'], ['greet() now takes a name, and the tests pass.'])

    def test_failed_and_incomplete_results_are_diagnosed_not_shown(self):
        records = rows()
        for record in records:
            if record.get('toolUseResult'):
                record['toolUseResult'] = 'interrupted by user' if record['uuid'] == 'd1-r' else {}
                break
        for record in records:
            content = record.get('message', {}).get('content')
            if isinstance(content, list) and content[0].get('type') == 'tool_result' and record['uuid'] == 'b2-r':
                content[0]['is_error'] = True
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'log.jsonl'
            write(path, records)
            report = parse_claude(path)
        self.assertEqual([turn['events'] for turn in report['turns']], [[], [], [], []])
        self.assertEqual(report['turns'][3]['status'], 'aborted')
        self.assertEqual(sorted(issue['kind'] for issue in report['diagnostics']),
                         ['unconfirmed_file_change', 'unconfirmed_file_change'])

    def test_results_without_structured_patch_use_logged_text(self):
        replaced = [{'type': 'assistant', 'uuid': 'a', 'message': {'id': 'm', 'content': [
            {'type': 'tool_use', 'id': 'call', 'name': 'Edit', 'input': {'file_path': PROJECT + '/a.txt'}}]}},
            {'type': 'user', 'uuid': 'b', 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'call', 'content': 'updated'}]},
             'toolUseResult': {'filePath': PROJECT + '/a.txt', 'originalFile': 'x\nx\ny\n',
                               'oldString': 'x', 'newString': 'z', 'replaceAll': True}}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'log.jsonl'
            write(path, [rows()[1], *replaced])
            operation = parse_claude(path)['turns'][0]['events'][0]['operations'][0]
        self.assertEqual(operation['diff'], f'--- {PROJECT}/a.txt\n+++ {PROJECT}/a.txt\n'
                         '@@ -1,3 +1,3 @@\n-x\n-x\n+z\n+z\n y\n')

    def test_replayed_prompt_and_noop_write_do_not_duplicate_turns_or_events(self):
        records = rows()
        replayed = [dict(record) for record in records if record['uuid'] in ('t1', 'a3', 'a3-r')]
        rewritten = {'type': 'user', 'uuid': 'again', 'toolUseResult': {'type': 'update', 'filePath': PROJECT + '/greeting.py',
                    'content': 'def greet():\n    return "hello"\n', 'structuredPatch': [], 'originalFile': 'same', 'userModified': False}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'log.jsonl'
            write(path, [records[1], records[4], records[5], *replayed, {**rewritten, 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'call-1', 'content': 'ok'}]}}])
            report = parse_claude(path)
        self.assertEqual([turn['id'] for turn in report['turns']], ['t1'])
        self.assertEqual(len(report['turns'][0]['events']), 1)
        self.assertEqual([issue['kind'] for issue in report['diagnostics']], ['duplicate_file_change'])

    def test_log_format_is_detected_from_the_file(self):
        self.assertEqual((log_agent(FIXTURE), log_agent(CODEX)), ('claude', 'codex'))
        self.assertEqual(parse_session(CODEX), parse_rollout(CODEX))
        self.assertIsInstance(reader_for(FIXTURE), ClaudeReader)
        self.assertNotIsInstance(reader_for(CODEX), ClaudeReader)


    def test_inline_subagent_records_do_not_enter_the_main_turn(self):
        records = [prompt(1),
            {'type': 'assistant', 'uuid': 'a1', 'isSidechain': False, 'message': {'id': 'm1', 'content': [
                {'type': 'tool_use', 'id': 'sub-1', 'name': 'Edit', 'input': {'file_path': PROJECT + '/a.txt'}}]}},
            {'type': 'user', 'uuid': 'sub-r', 'isSidechain': True, 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'sub-1', 'content': 'updated'}]},
             'toolUseResult': {'filePath': PROJECT + '/a.txt', 'structuredPatch': [
                 {'oldStart': 1, 'oldLines': 1, 'newStart': 1, 'newLines': 1, 'lines': ['-a', '+b']}]}},
            {'type': 'assistant', 'uuid': 'sub-a', 'isSidechain': True, 'message': {'id': 'sub-m', 'stop_reason': 'end_turn',
                'content': [{'type': 'text', 'text': 'Subagent finished the task'}]}},
            {'type': 'user', 'uuid': 'sub-p', 'isSidechain': True, 'message': {'role': 'user', 'content': 'Subagent task'}},
            answer(1)]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'log.jsonl'
            write(path, records)
            report = parse_claude(path)
        self.assertEqual([turn['id'] for turn in report['turns']], ['turn-1'])
        turn = report['turns'][0]
        self.assertEqual((turn['events'], turn['answers'], turn['status'], turn['inputs']),
                         ([], ['Answer number 1'], 'completed', ['Question number 1 for the synthetic session']))

    def test_interrupt_record_aborts_the_current_turn_without_starting_a_new_one(self):
        records = [prompt(1),
            {'type': 'assistant', 'uuid': 'a1', 'message': {'id': 'm1', 'stop_reason': None,
                'content': [{'type': 'thinking', 'thinking': '...'}]}},
            {'type': 'user', 'uuid': 'int-1', 'message': {'role': 'user', 'content': [
                {'type': 'text', 'text': '[Request interrupted by user]'}]}},
            {'type': 'user', 'uuid': 'int-2', 'message': {'role': 'user', 'content': '[Request interrupted by user for tool use]'}}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'log.jsonl'
            write(path, records)
            report = parse_claude(path)
        self.assertEqual([(turn['id'], turn['status'], turn['inputs']) for turn in report['turns']],
                         [('turn-1', 'aborted', ['Question number 1 for the synthetic session'])])
        self.assertFalse(is_prompt(records[2]) or is_interrupt(records[0]))
        self.assertTrue(is_interrupt(records[2]) and is_interrupt(records[3]))

class ClaudeReaderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / f'{SESSION}.jsonl'

    def load(self, reader):
        update = reader.poll()
        while update['history']['has_more']:
            update = reader.load_older()
        return reader.poll()

    def test_tail_paging_matches_full_parse_and_keeps_appending(self):
        records = []
        for index in range(130):
            records.extend([prompt(index), answer(index)])
        write(self.path, records)
        reader = reader_for(self.path)
        first = reader.poll()
        self.assertEqual((len(first['report']['turns']), first['history']['has_more']), (100, True))
        final = self.load(reader)
        self.assertEqual(len(final['report']['turns']), 130)
        self.assertEqual(without_positions(final['report']), parse_claude(self.path))
        self.assertEqual(final['history']['has_more'], False)
        self.assertIsNone(reader.poll(changes_only=True)['report'])
        with self.path.open('a') as stream:
            stream.write(json.dumps(prompt(130)) + '\n' + json.dumps(answer(130)) + '\n')
        update = reader.poll(changes_only=True)
        self.assertEqual(len(update['report']['turns']), 131)
        self.assertEqual(update['report']['turns'][-1]['status'], 'completed')

    def test_final_answer_is_published_before_the_next_record_arrives(self):
        write(self.path, [prompt(1)])
        reader = reader_for(self.path)
        self.assertEqual(reader.poll()['report']['turns'][0]['status'], 'running')
        with self.path.open('a') as stream:
            stream.write(json.dumps(answer(1)) + '\n')
        turn = reader.poll()['report']['turns'][0]
        self.assertEqual((turn['status'], turn['answers']), ('completed', ['Answer number 1']))

    def test_records_of_unloaded_older_turn_are_not_reported_as_issues(self):
        records = []
        for index in range(102):
            records.append(prompt(index))
            records.append({'type': 'assistant', 'uuid': f'a{index}', 'message': {'id': f'm{index}', 'content': [
                {'type': 'tool_use', 'id': f'call-{index}', 'name': 'Edit', 'input': {'file_path': '/example/a.txt'}}]}})
            records.append({'type': 'user', 'uuid': f'r{index}', 'toolUseResult': {'filePath': '/example/a.txt',
                'structuredPatch': [{'oldStart': 1, 'oldLines': 1, 'newStart': 1, 'newLines': 1, 'lines': ['-a', '+b']}]}})
            records.append(answer(index))
        write(self.path, records)
        reader = reader_for(self.path)
        first = reader.poll()
        self.assertEqual((len(first['report']['turns']), first['report']['diagnostics'], first['report']['unassigned']),
                         (100, [], []))
        final = self.load(reader)
        self.assertEqual(without_positions(final['report']), parse_claude(self.path))


    def test_text_without_stop_reason_is_not_published_as_the_final_answer(self):
        write(self.path, [prompt(1)])
        reader = reader_for(self.path, paged=False)
        reader.poll()
        with self.path.open('a') as stream:
            stream.write(json.dumps({'type': 'assistant', 'uuid': 'a1', 'message': {'id': 'm1', 'stop_reason': None,
                             'content': [{'type': 'text', 'text': 'I will check the file first'}]}}) + '\n')
        turn = reader.poll()['report']['turns'][0]
        self.assertEqual((turn['status'], turn['answers']), ('running', []))
        stream = self.path.open('a')
        stream.write(json.dumps({'type': 'assistant', 'uuid': 'a2', 'message': {'id': 'm1', 'stop_reason': 'tool_use',
                         'content': [{'type': 'tool_use', 'id': 'c1', 'name': 'Bash', 'input': {}}]}}) + '\n')
        stream.write(json.dumps(answer(1)) + '\n')
        stream.close()
        turn = reader.poll()['report']['turns'][0]
        self.assertEqual((turn['status'], turn['answers']), ('completed', ['Answer number 1']))

    def test_loaded_older_page_includes_replayed_trailing_answer_immediately(self):
        write(self.path, [prompt(0), answer(0), prompt(1), answer(1), prompt(2), answer(2)])
        reader = ClaudeReader(self.path, initial_turns=2, page_turns=1)
        first = reader.poll()
        # 尾部窗口从 turn-0 的回答开始，只加载 turn-1 和 turn-2。
        self.assertEqual([turn['id'] for turn in first['report']['turns']], ['turn-1', 'turn-2'])
        update = reader.load_older()
        turns = update['report']['turns']
        self.assertEqual([turn['id'] for turn in turns], ['turn-0', 'turn-1', 'turn-2'])
        self.assertEqual((turns[0]['answers'], turns[0]['status']), (['Answer number 0'], 'completed'))

class ClaudeBindingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.root = self.home / 'projects' / '-example-project'
        self.root.mkdir(parents=True)
        environment = patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.source = self.root / f'{SESSION}.jsonl'
        self.source.write_bytes(FIXTURE.read_bytes())
        self.other = self.root / 'other.jsonl'
        self.other.write_text(''.join(json.dumps(record).replace(SESSION, 'other') + '\n' for record in rows()))

    def test_native_id_locates_the_claude_log_and_opens_claude_reader(self):
        self.assertEqual(find_rollout(SESSION, agent='claude'), self.source)
        ui = ReviewUI(binding={'binary': 'herdr', 'pane_id': 'claude-pane'})
        self.addCleanup(ui.close)
        with patch('herdr_turn_review.host.call', return_value=claude_agents()):
            settle(ui, 1)
        self.assertIsInstance(ui.reader, ClaudeReader)
        self.assertEqual((ui.agent, ui.binding['agent']), ('claude', 'claude'))
        self.assertFalse(ui.error)
        self.assertEqual(len(ui.report['turns']), 4)
        # 最新一轮没有文件修改；切换到有修改的一轮查看文件和差异。
        ui.follow = False
        ui.turn_index = 1
        screen = Screen()
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        self.assertTrue(any('CLAUDE TURN REVIEW' in text for text in screen.writes))
        self.assertTrue(any('Make the greeting configurable' in text for text in screen.writes))
        self.assertTrue(any('Claude source claude-pane' in text for text in screen.writes))
        self.assertTrue(any('greeting.py' in text for text in screen.writes))

    def test_header_must_match_and_multiple_logs_are_not_guessed(self):
        with self.assertRaisesRegex(ValueError, 'waiting for its log'):
            find_rollout('22222222-2222-4333-8444-555555555555', agent='claude')
        self.source.write_bytes(FIXTURE.read_bytes().replace(SESSION.encode(), b'22222222-2222-4333-8444-555555555555'))
        with self.assertRaises(ValueError):
            find_rollout(SESSION, agent='claude')
        self.source.write_bytes(FIXTURE.read_bytes())
        copy = self.root / 'copy'
        copy.mkdir()
        (copy / self.source.name).write_bytes(FIXTURE.read_bytes())
        with self.assertRaisesRegex(ValueError, 'multiple logs'):
            find_rollout(SESSION, agent='claude')

    def test_registered_foreground_session_is_recovered_without_native_id(self):
        ui = ReviewUI(binding={'binary': 'herdr', 'pane_id': 'claude-pane'})
        self.addCleanup(ui.close)
        processes = {'ok': True, 'output': json.dumps({'result': {'process_info': {'pane_id': 'claude-pane',
                         'foreground_processes': [{'pid': 274249}]}}})}
        with patch('herdr_turn_review.host.call', side_effect=[claude_agents(native=False), {'ok': True, 'output': ''}, processes]), \
                patch('herdr_turn_review.claude.registry_session', return_value={
                    'session_id': SESSION, 'path': None, 'root': self.home / 'projects'}) as registry:
            settle(ui, 1)
        registry.assert_called_once_with([274249])
        self.assertEqual((ui.bound_session_id, ui.source_diagnostics['session_source']), (SESSION, 'source_process'))
        self.assertEqual(len(ui.report['turns']), 4)

    def test_registry_follows_parked_background_session_of_the_interactive_process(self):
        registry = self.home / 'sessions'
        registry.mkdir()
        entries = {274249: {'pid': 274249, 'kind': 'interactive', 'sessionId': 'interactive', 'parkedJobId': 'job-1'},
                   294406: {'pid': 294406, 'kind': 'bg', 'sessionId': 'spare', 'jobId': 'spare'},
                   294422: {'pid': 294422, 'kind': 'bg', 'sessionId': 'active', 'jobId': 'job-1'}}
        for pid, entry in entries.items():
            (registry / f'{pid}.json').write_text(json.dumps(entry))
        proc = self.home / 'proc'
        for pid, parent in ((274249, 1), (294406, 274249), (294422, 274249), (99, 1)):
            (proc / str(pid)).mkdir(parents=True)
            (proc / str(pid) / 'stat').write_text(f'{pid} (claude) S {parent} 1 1 0')
        self.assertEqual(registry_session([274249], proc, self.home)['session_id'], 'active')
        # 没有停放的后台会话时使用前台进程自己的会话；后代进程单独运行时取唯一的交互会话。
        (registry / '274249.json').write_text(json.dumps({**entries[274249], 'parkedJobId': None}))
        self.assertEqual(registry_session([274249], proc, self.home)['session_id'], 'interactive')
        (registry / '274249.json').unlink()
        with self.assertRaisesRegex(ValueError, 'multiple Claude Code sessions'):
            registry_session([274249], proc, self.home)
        (registry / '294406.json').unlink()
        self.assertEqual(registry_session([274249], proc, self.home)['session_id'], 'active')
        with self.assertRaisesRegex(ValueError, 'No registered Claude Code session'):
            registry_session([99], proc, self.home)

    def test_visible_question_selects_one_same_project_log(self):
        other = rows()
        for record in other:
            if record.get('uuid') == 't1':
                record['message']['content'] = 'A completely different first question'
        self.other.write_text(''.join(json.dumps(record).replace(SESSION, 'other-session') + '\n' for record in other))
        sessions = claude_sessions(self.home / 'projects', PROJECT)
        self.assertEqual(sorted(session['id'][:8] for session in sessions), ['11111111', 'other-se'])
        screen = '  > Add a greeting module\n  ⎿  Done\n\n❯ \n'
        locator = RolloutLocator()
        self.assertEqual(visible_questions(screen), ['Addagreetingmodule'])
        result = locator.terminal_locator.recover('herdr', 'claude-pane', PROJECT, self.home / 'projects',
                                                  screen=screen, agent='claude')
        self.assertEqual(result['session_id'], SESSION)

    BOX = '─' * 20 + ' demo · claude ' + '─' * 20 + '\n❯ \n' + '─' * 53 + '\n  ⏵⏵ auto mode\n'

    def screen(self, *rows):
        return '\n'.join(rows) + '\n\n' + self.BOX

    def binding(self, locator, screen, registry):
        """registry 为 None 时，进程登记不得被使用。"""
        calls = [claude_agents(native=False), {'ok': True, 'output': screen}]
        registered = {'side_effect': AssertionError('process registration must not be used')}
        if registry is not None:
            registered = registry
            calls.append({'ok': True, 'output': json.dumps({'result': {'process_info': {
                'pane_id': 'claude-pane', 'foreground_processes': [{'pid': 274249}]}}})})
        with patch('herdr_turn_review.host.call', side_effect=calls), \
                patch('herdr_turn_review.claude.registry_session', **registered):
            return locator.binding({'binary': 'herdr', 'pane_id': 'claude-pane'}, self.home / 'projects')

    def distinguish_other(self):
        """默认两份日志内容相同；让另一份日志的提问和正文都不同，才能唯一匹配。"""
        other = rows()
        for record in other:
            message = record.get('message') or {}
            if record.get('type') == 'user' and isinstance(message.get('content'), str) and record.get('uuid', '').startswith('t'):
                message['content'] = 'A completely different question for ' + record['uuid']
            if record.get('type') == 'assistant' and isinstance(message.get('content'), list):
                for block in message['content']:
                    if block.get('type') == 'text':
                        block['text'] = 'A different explanation that belongs to the other session.'
        self.other.write_text(''.join(json.dumps(record).replace(SESSION, 'other-session') + '\n' for record in other))

    def test_visible_question_recognizes_current_terminal_format(self):
        # 当前版本用“❯ 提问”和“● 回复”，输入框位于两条横线之间，上边框可带标签。
        screen = self.screen('❯ Add a greeting module', '', '  Thought for 2s', '', '● Added greeting.py with one function.')
        self.assertEqual(visible_questions(screen), ['Addagreetingmodule'])
        # 输入框中尚未提交的内容不是提问；没有横线时，最后一条提问之后须已出现回复。
        self.assertEqual(visible_questions('❯ Add a greeting module\n❯ \n'), [])
        self.assertEqual(visible_questions('❯ Add a greeting module\n\n● Added greeting.py\n\n❯ \n'), ['Addagreetingmodule'])
        self.assertEqual(visible_questions('❯ Add a greeting module\n\n' + self.BOX.replace('❯ \n', '❯ still typing a long draft\n')),
                         ['Addagreetingmodule'])
        # 中文等语言的提问通常很短；已提交的短提问同样足以确认会话，过短的除外。
        self.assertEqual(visible_questions(screen.replace('Add a greeting module', '推送仓库')), ['推送仓库'])
        self.assertEqual(visible_questions(screen.replace('Add a greeting module', 'Go on')), ['Goon'])
        self.assertEqual(visible_questions(screen.replace('Add a greeting module', '好的')), [])
        # 早期画面的“> 提问”格式继续有效。
        self.assertEqual(visible_questions('  > Add a greeting module\n  ⎿  Done\n\n❯ \n'), ['Addagreetingmodule'])

    def test_reply_text_identifies_session_after_question_scrolled_off(self):
        self.distinguish_other()
        note = 'It defines greet(), which returns a greeting for the given name.'
        screen = self.screen('● ' + note, '', '  ⎿  Read(10 lines)', '', '● Read(greeting.py)…')
        self.assertEqual(visible_notes(screen), ['Itdefinesgreetwhichreturnsagreetingforthegivenname'])
        result = RolloutLocator().terminal_locator.recover('herdr', 'claude-pane', PROJECT, self.home / 'projects',
                                                           screen=screen, agent='claude')
        self.assertEqual(result['session_id'], SESSION)
        # 工具调用行和过短文本不能单独确定会话。
        with self.assertRaisesRegex(ValueError, 'no sufficiently long'):
            RolloutLocator().terminal_locator.recover('herdr', 'claude-pane', PROJECT, self.home / 'projects',
                                                      screen=self.screen('● Read(greeting.py)…', '● Done.'), agent='claude')

    def test_short_question_and_formatted_log_text_match_the_plain_terminal_text(self):
        # 终端显示的是去掉 Markdown 标记和多余空白的文本，日志中则保留反引号等原文。
        records = rows()
        for record in records:
            message = record.get('message') or {}
            if record.get('uuid') == 't1':
                message['content'] = '又不能识别了'
            if record.get('uuid') == 'a4':
                message['content'][0]['text'] = '推送完成，GitHub 上的 `main` 现在与本地一致，最新提交是 `a65739b`。'
        write(self.source, records)
        self.distinguish_other()
        shown = '推送完成，GitHub 上的 main 现在与本地一致，最新提交是 a65739b。'
        question = self.screen('❯ 又不能识别了', '', '● 正在检查')
        reply = self.screen('● ' + shown, '', '  ⎿  Ran 4 tests in 0.012s')
        self.assertEqual((visible_questions(question), visible_notes(question)), (['又不能识别了'], []))
        self.assertEqual((visible_questions(reply), visible_notes(reply)),
                         ([], ['推送完成GitHub上的main现在与本地一致最新提交是a65739b']))
        for screen in (question, reply):
            result = RolloutLocator().terminal_locator.recover('herdr', 'claude-pane', PROJECT, self.home / 'projects',
                                                               screen=screen, agent='claude')
            self.assertEqual(result['session_id'], SESSION)

    def test_pane_content_identifies_session_before_process_registration(self):
        self.distinguish_other()
        registry = {'return_value': {'session_id': 'empty-session', 'path': None, 'root': self.home / 'projects'}}
        result = self.binding(RolloutLocator(), self.screen('❯ Make the greeting configurable and run the tests', '',
                                                            '● greet() now takes a name'), registry)
        self.assertEqual((result['binding']['session_id'], result['binding']['session_source'], result['path']),
                         (SESSION, 'terminal_question', self.source))
        self.assertEqual(result['error'], '')
        with patch('herdr_turn_review.claude.registry_session') as registered:
            self.binding(RolloutLocator(), self.screen('❯ Make the greeting configurable and run the tests', '',
                                                       '● greet() now takes a name'), None)
        registered.assert_not_called()

    def test_identified_session_is_kept_while_pane_content_cannot_be_matched(self):
        self.distinguish_other()
        locator = RolloutLocator()
        first = self.binding(locator, self.screen('❯ Make the greeting configurable and run the tests', '',
                                                  '● greet() now takes a name'), None)
        self.assertEqual(first['binding']['session_id'], SESSION)
        # 提问和正文滚出画面后，不改用进程登记中另有日志的其他会话。
        later = self.binding(locator, self.screen('  ⎿  Ran 4 tests in 0.012s', '', '  OK'),
                             {'return_value': {'session_id': 'other', 'path': None, 'root': self.home / 'projects'}})
        self.assertEqual((later['binding']['session_id'], later['binding']['session_source'], later['path']),
                         (SESSION, 'last_terminal_match', self.source))
        # 画面中出现另一会话的提问时才切换。
        switched = self.binding(locator, self.screen('❯ A completely different question for t2', '', '● A different explanation that belongs to the other session.'),
                                {'return_value': {'session_id': 'other', 'path': None, 'root': self.home / 'projects'}})
        self.assertEqual((switched['binding']['session_id'], switched['binding']['session_source']),
                         ('other-session', 'terminal_question'))

    def test_unmatched_pane_and_registered_session_without_log_explains_how_to_proceed(self):
        result = self.binding(RolloutLocator(), self.screen('  ⎿  Ran 4 tests in 0.012s'),
                              {'return_value': {'session_id': 'empty-session', 'path': None,
                                                'root': self.home / 'projects'}})
        self.assertIsNone(result['path'])
        self.assertIn('waiting for its log', result['error'])
        self.assertIn('Show a question or reply on the source pane', result['error'])
        self.assertEqual((result['diagnostics']['visible_questions'], result['diagnostics']['visible_notes']), (0, 0))

    def test_waiting_state_names_claude_when_nothing_identifies_the_session(self):
        locator = RolloutLocator()
        processes = {'ok': True, 'output': json.dumps({'result': {'process_info': {
            'pane_id': 'claude-pane', 'foreground_processes': [{'pid': 5}]}}})}
        screen = '  ● Ran the tests\n\n❯ \n'
        with patch('herdr_turn_review.host.call', side_effect=[claude_agents(native=False), {'ok': True, 'output': screen},
                                                          processes]), \
                patch('herdr_turn_review.claude.registry_session', side_effect=ValueError('No registered Claude Code session')):
            result = locator.binding({'binary': 'herdr', 'pane_id': 'claude-pane'}, self.home / 'projects')
        self.assertIsNone(result['path'])
        self.assertIn('current Claude Code session ID', result['error'])
        self.assertIn('No registered Claude Code session', result['error'])
        self.assertEqual(result['diagnostics']['agent'], 'claude')
        self.assertEqual(result['diagnostics']['sessions_root'], str(self.home / 'projects'))

    def test_waiting_claude_binding_already_shows_claude_title_and_source(self):
        ui = ReviewUI(sessions_root=self.root, project=PROJECT,
                      binding={'binary': 'herdr', 'pane_id': 'claude-pane', 'agent': 'claude'})
        self.addCleanup(ui.close)
        with patch('herdr_turn_review.host.call', return_value=claude_agents(identifier='22222222-2222-4333-8444-555555555555')):
            settle(ui, 1)
        self.assertIsNone(ui.reader)
        screen = Screen()
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            ui.draw(screen)
        self.assertTrue(any('CLAUDE TURN REVIEW' in text for text in screen.writes))
        self.assertTrue(any('Claude source claude-pane' in text for text in screen.writes))
        self.assertFalse(any('CODEX TURN REVIEW' in text for text in screen.writes))

    def test_standalone_browse_lists_and_opens_claude_sessions(self):
        sessions = discover_project_sessions(self.home / 'sessions', PROJECT)
        self.assertEqual([(session['id'], session['agent']) for session in sessions], [(SESSION, 'claude'), ('other', 'claude')])
        ui = ReviewUI(project=PROJECT, sessions_root=self.home / 'sessions')
        self.addCleanup(ui.close)
        settle(ui, 1)
        self.assertIsInstance(ui.reader, ClaudeReader)
        self.assertEqual(ui.report['session']['id'], SESSION)


if __name__ == '__main__':
    unittest.main()
