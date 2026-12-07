from pathlib import Path
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from time import perf_counter
import unittest
from unittest.mock import MagicMock, patch

from herdr_turn_review.editor import EditorProcess, command_for, config_path, launch, run_terminal, settings
from herdr_turn_review.tui import ReviewUI, group_files
from tests.helpers import settle
from tests.test_tui import Screen, file_operation


class EditorTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / '中文 file;$(ignored).py'
        self.path.write_text('value = 1\n')
        self.config = self.root / 'config.toml'
        self.file = {'path': str(self.path), 'operations': [
            {'diff': '@@ -1 +17 @@\n-old\n+new\n'}]}
        environment = patch.dict('os.environ', {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def test_config_preserves_path_as_single_argument_and_changed_line(self):
        self.config.write_text('[editor]\ncommand = ["code", "--goto", "{file}:{line}"]\nwait = false\n')
        command, wait = command_for(self.file, self.config)
        self.assertEqual(command, ['code', '--goto', f'{self.path}:17'])
        self.assertFalse(wait)

    def test_placeholders_inside_file_or_directory_names_are_literal(self):
        directory = self.root / 'folder-{file}-{line}'
        directory.mkdir()
        self.config.write_text('[editor]\ncommand = ["code", "--goto", "{file}:{line}", "{line}", "{unknown}"]\n')
        for name in ('example-{line}.py', '中文 {file}-{line}-{unknown}.py'):
            with self.subTest(name=name):
                path = directory / name
                path.write_text('value = 1\n')
                file = {**self.file, 'path': str(path)}
                argv, _ = command_for(file, self.config)
                self.assertEqual(argv, ['code', '--goto', f'{path}:17', '17', '{unknown}'])

    def test_appended_file_argument_preserves_literal_placeholders(self):
        path = self.root / 'example-{line}-{file}.py'
        path.write_text('value = 1\n')
        self.config.write_text('[editor]\ncommand = ["code", "--line", "{line}"]\n')
        argv, _ = command_for({**self.file, 'path': str(path)}, self.config)
        self.assertEqual(argv, ['code', '--line', '17', str(path)])

    def test_real_editor_process_receives_unmodified_placeholder_filename(self):
        path = self.root / '中文 {line}-{file}-\\name.py'
        path.write_text('value = 1\n')
        script = self.root / 'argv_editor.py'
        script.write_text('import json, sys\nprint(json.dumps(sys.argv[1:], ensure_ascii=False))\n')
        command = [sys.executable, str(script), '{file}:{line}', '{file}']
        self.config.write_text('[editor]\ncommand = ' + json.dumps(command) + '\nwait = false\n')
        argv, _ = command_for({**self.file, 'path': str(path)}, self.config)
        child = launch(argv, self.root)
        self.assertEqual(child.wait(timeout=3), 0)
        self.assertTrue(child.done.wait(1))
        self.assertEqual(json.loads(child.output()), [f'{path}:17', str(path)])

    def test_visual_editor_fallback_and_terminal_wait(self):
        with patch.dict('os.environ', {'VISUAL': 'nvim -f', 'EDITOR': 'ignored'}):
            command, wait = command_for(self.file, self.config)
        self.assertEqual(command, ['nvim', '-f', str(self.path)])
        self.assertTrue(wait)

    def test_default_code_command(self):
        command, wait = command_for(self.file, self.config)
        self.assertEqual(command, ['code', '--reuse-window', '--goto', f'{self.path}:17'])
        self.assertFalse(wait)

    def test_invalid_config_and_missing_file_are_reported(self):
        self.config.write_text('[editor]\ncommand = "code {file}"\n')
        with self.assertRaisesRegex(ValueError, 'array of strings'):
            settings(self.config)
        self.config.write_text('[editor]\nwait = "false"\n')
        with self.assertRaisesRegex(ValueError, 'true or false'):
            settings(self.config)
        self.config.unlink()
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, 'missing or deleted'):
            command_for(self.file, self.config)

    def test_config_path_precedence(self):
        with patch.dict('os.environ', {'HERDR_TURN_REVIEW_CONFIG': '/override.toml', 'HERDR_PLUGIN_CONFIG_DIR': '/plugin'}):
            self.assertEqual(config_path('/explicit.toml'), Path('/explicit.toml'))
            self.assertEqual(config_path(), Path('/override.toml'))
        with patch.dict('os.environ', {'HERDR_PLUGIN_CONFIG_DIR': '/plugin'}):
            self.assertEqual(config_path(), Path('/plugin/config.toml'))

    def test_gui_launcher_executes_exact_arguments_without_shell(self):
        output = self.root / 'received.txt'
        script = self.root / 'editor.py'
        script.write_text('import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(sys.argv[2])\n')
        child = launch([sys.executable, str(script), str(output), str(self.path)], self.root)
        self.assertEqual(child.wait(timeout=5), 0)
        self.assertEqual(output.read_text(), str(self.path))

    def test_key_e_launches_current_file(self):
        ui = ReviewUI(config=self.config)
        with patch.object(ui, 'files', return_value=[self.file]), \
                patch('herdr_turn_review.editor.launch', return_value=MagicMock()) as start:
            ui.key(ord('e'), 24)
        self.assertEqual(start.call_args.args[0][-1], f'{self.path}:17')
        self.assertIn('Requested editor', ui.notice)

    def test_editor_opens_final_path_and_latest_line_after_multiple_renames(self):
        first, middle, final = (self.root / name for name in ('a.py', 'b.py', 'c.py'))
        final.write_text('current file')
        operations = [file_operation(first, middle, line=17), file_operation(middle, final, line=29)]
        turn = {'events': [{'line': i, 'operations': [operation]} for i, operation in enumerate(operations)]}
        ui = ReviewUI(config=self.config)
        self.addCleanup(ui.close)
        with patch.object(ui, 'files', return_value=group_files(turn)), \
                patch('herdr_turn_review.editor.launch', return_value=MagicMock()) as launch_editor:
            ui.key(ord('e'), 24)
        self.assertEqual(launch_editor.call_args.args[0][-1], f'{final}:29')
        self.assertFalse(ui.editor_dialog)

    def test_editor_notice_expires_and_pagination_status_returns(self):
        fixture = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'
        ui = ReviewUI(fixture, config=self.config)
        self.addCleanup(ui.close)
        settle(ui, 0)
        child = MagicMock()
        child.poll.return_value = 0
        child.output.return_value = 'editor exited normally'
        with patch.object(ui, 'files', return_value=[self.file]), \
                patch('herdr_turn_review.editor.launch', return_value=child), \
                patch('herdr_turn_review.tui.time.monotonic', return_value=0):
            ui.key(ord('e'), 24)
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            settle(ui, 2)
            screen = Screen((24, 120))
            ui.draw(screen)
            self.assertIn('Requested editor', '\n'.join(screen.writes))
            settle(ui, 6)
            ui.draw(screen)
        self.assertEqual(ui.notice, '')
        self.assertIn('Loaded 2 turns', '\n'.join(screen.writes))
        self.assertEqual(ui.editor_detail['output'], 'editor exited normally')

    def test_terminal_editor_restores_curses_even_if_launch_fails(self):
        self.config.write_text('[editor]\ncommand = ["nvim", "{file}"]\nwait = true\n')
        ui = ReviewUI(config=self.config)
        screen = MagicMock()
        with patch.object(ui, 'files', return_value=[self.file]), \
                patch('herdr_turn_review.tui.curses.def_prog_mode'), \
                patch('herdr_turn_review.tui.curses.endwin'), \
                patch('herdr_turn_review.tui.curses.reset_prog_mode') as restore, \
                patch('herdr_turn_review.editor.run_terminal', side_effect=FileNotFoundError('nvim missing')):
            ui.edit_current_file(screen)
        restore.assert_called_once()
        screen.touchwin.assert_called_once()
        self.assertIn('Failed to open editor', ui.notice)

    def test_empty_selection_reports_instead_of_launching(self):
        ui = ReviewUI(config=self.config)
        ui.key(ord('e'), 24)
        self.assertIn('No file to open', ui.notice)

    def test_nonzero_editor_output_is_captured_and_shown_with_config(self):
        fixture = Path(__file__).parents[1] / 'examples/demo-rollout.jsonl'
        child = launch([sys.executable, '-c', 'import sys; print("具体错误：无法连接编辑器", file=sys.stderr); sys.exit(7)'], self.root)
        self.assertEqual(child.wait(timeout=5), 7)
        ui = ReviewUI(source=fixture, config=self.config)
        detail = {'config_path': str(self.config), 'config_exists': False,
                  'source': 'Default VS Code', 'argv': ['code', str(self.path)]}
        ui.editors.append((child, detail))
        ui.refresh(1)
        self.assertTrue(ui.editor_dialog)
        lines = '\n'.join(ui.editor_lines(200))
        self.assertIn('具体错误：无法连接编辑器', lines)
        self.assertIn(str(self.config), lines)
        self.assertIn('code 7', lines)
        self.assertIn('code', lines)
        ui.key(27, 24)
        self.assertFalse(ui.editor_dialog)
        ui.key(ord('d'), 24)
        self.assertTrue(ui.editor_dialog)

    def test_large_editor_output_is_drained_without_unbounded_memory(self):
        child = launch([sys.executable, '-c', 'import sys; sys.stderr.write("x" * 200000 + "FINAL ERROR"); sys.exit(2)'], self.root)
        self.assertEqual(child.wait(timeout=5), 2)
        self.assertTrue(child.done.wait(1))
        self.assertLessEqual(len(child.tail), 16384)
        self.assertIn('FINAL ERROR', child.output())

    def test_invalid_editor_config_shows_full_diagnostic_path(self):
        self.config.write_text('[editor]\ncommand = "invalid"\n')
        ui = ReviewUI(config=self.config)
        with patch.object(ui, 'files', return_value=[self.file]):
            ui.edit_current_file()
        self.assertTrue(ui.editor_dialog)
        self.assertIn(str(self.config), '\n'.join(ui.editor_lines(200)))
        self.assertIn('array of strings', ui.editor_detail['error'])

    def test_settings_explain_environment_fallback_and_missing_config(self):
        with patch.dict('os.environ', {'VISUAL': 'cursor'}):
            selected = settings(self.config)
        self.assertEqual(selected['source'], 'VISUAL')
        self.assertEqual(selected['config_path'], str(self.config))
        self.assertFalse(selected['config_exists'])

    def test_terminal_stderr_remains_a_tty_and_failure_is_captured(self):
        with patch('herdr_turn_review.editor.sys.stderr', io.StringIO()):
            status, output = run_terminal([sys.executable, '-c',
                'import sys; assert sys.stderr.isatty(); print("terminal editor failed", file=sys.stderr); sys.exit(9)'], self.root)
        self.assertEqual(status, 9)
        self.assertIn('terminal editor failed', output)

    def capture_with_retained_writer(self):
        # 模拟启动器的子进程继承输出管道：启动器退出后，写端仍然打开。
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        process = subprocess.Popen([sys.executable, '-c',
            'import sys; print("launcher error", file=sys.stderr); sys.exit(7)'],
            stdout=write_fd, stderr=subprocess.STDOUT)
        capture = EditorProcess(process, os.fdopen(read_fd, 'rb', buffering=0))
        self.addCleanup(capture.close)
        return capture, write_fd

    def test_capture_ends_after_launcher_exit_even_when_pipe_is_inherited(self):
        capture, write_fd = self.capture_with_retained_writer()
        self.assertEqual(capture.process.wait(timeout=3), 7)
        # 没有界面 poll 驱动，读取线程也必须自主结束。
        self.assertTrue(capture.done.wait(1))
        capture.thread.join(timeout=1)
        self.assertFalse(capture.thread.is_alive())
        self.assertTrue(capture.stream.closed)
        self.assertIn('launcher error', capture.output())
        os.fstat(write_fd)  # 写端未关闭，证明退出不是依赖 EOF。

    def test_repeated_launches_do_not_accumulate_capture_threads(self):
        captures = [self.capture_with_retained_writer()[0] for _ in range(4)]
        for capture in captures:
            capture.process.wait(timeout=3)
        for capture in captures:
            self.assertTrue(capture.done.wait(1))
            capture.thread.join(timeout=1)
            self.assertFalse(capture.thread.is_alive())
            self.assertTrue(capture.stream.closed)

    def test_explicit_close_releases_capture_without_terminating_editor(self):
        capture = launch([sys.executable, '-c', 'import time; time.sleep(10)'], self.root)
        try:
            started = perf_counter()
            capture.close()
            capture.close()  # 重复清理安全。
            self.assertLess(perf_counter() - started, 0.2)
            self.assertTrue(capture.done.wait(1))
            capture.thread.join(timeout=1)
            self.assertTrue(capture.stream.closed)
            self.assertFalse(capture.thread.is_alive())
            self.assertIsNone(capture.process.poll())
        finally:
            capture.process.terminate()  # 仅清理本测试创建的占位进程。
            capture.process.wait(timeout=3)

    @contextmanager
    def blocked_forwarding(self):
        input_read, input_write = os.pipe()
        output_read, output_write = os.pipe()
        os.set_blocking(output_write, False)
        while True:
            try:
                os.write(output_write, b'x' * 4096)
            except BlockingIOError:
                break
        os.set_blocking(output_write, True)
        process = MagicMock()
        process.poll.return_value = None
        capture = EditorProcess(process, os.fdopen(input_read, 'rb', buffering=0), output_write)
        try:
            os.write(input_write, b'blocked editor output\n')
            deadline = perf_counter() + 1
            while not capture.output() and perf_counter() < deadline:
                capture.done.wait(0.005)
            self.assertIn('blocked editor output', capture.output())
            yield capture, process, output_read, output_write
        finally:
            capture.close()
            # 即使旧实现回归为阻塞写，也能释放测试线程后再报告失败。
            os.set_blocking(output_read, False)
            try:
                while os.read(output_read, 65536):
                    pass
            except BlockingIOError:
                pass
            capture.thread.join(timeout=1)
            for descriptor in (input_write, output_read, output_write):
                os.close(descriptor)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'pipe reopening uses /proc')
    def test_close_ends_capture_when_output_target_stays_blocked(self):
        with self.blocked_forwarding() as (capture, process, _, destination):
            owned = capture.forward_fd
            self.assertIsNotNone(owned)
            self.assertNotEqual(owned, destination)
            self.assertTrue(os.get_blocking(destination))
            self.assertFalse(os.get_blocking(owned))
            capture.close()
            capture.close()
            self.assertTrue(capture.done.wait(1))
            capture.thread.join(timeout=1)
            self.assertFalse(capture.thread.is_alive())
            self.assertTrue(capture.stream.closed)
            with self.assertRaises(OSError):
                os.fstat(owned)
            os.fstat(destination)
            self.assertTrue(os.get_blocking(destination))
            process.terminate.assert_not_called()
            process.kill.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith('linux'), 'pipe reopening uses /proc')
    def test_launcher_exit_ends_capture_even_when_forward_target_is_blocked(self):
        with self.blocked_forwarding() as (capture, process, _, destination):
            process.poll.return_value = 7
            self.assertTrue(capture.done.wait(1))
            self.assertEqual(capture.poll(), 7)
            self.assertIn('blocked editor output', capture.output())
            os.fstat(destination)
            process.terminate.assert_not_called()
            process.kill.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith('linux'), 'pipe reopening uses /proc')
    def test_forwarding_continues_when_target_becomes_writable(self):
        with self.blocked_forwarding() as (capture, _, output_read, _):
            os.set_blocking(output_read, False)
            received = bytearray()
            deadline = perf_counter() + 1
            while b'blocked editor output\n' not in received and perf_counter() < deadline:
                try:
                    received.extend(os.read(output_read, 65536))
                except BlockingIOError:
                    capture.done.wait(0.005)
            self.assertIn(b'blocked editor output\n', received)
            self.assertFalse(capture.done.is_set())

    def test_tty_forwarding_keeps_original_terminal_flags_and_descriptor(self):
        import pty
        import select
        master, slave = pty.openpty()
        input_read, input_write = os.pipe()
        process = MagicMock()
        process.poll.return_value = None
        capture = EditorProcess(process, os.fdopen(input_read, 'rb', buffering=0), slave)
        try:
            self.assertTrue(os.get_blocking(slave))
            self.assertFalse(os.get_blocking(capture.forward_fd))
            os.write(input_write, b'TTY FORWARD\n')
            readable, _, _ = select.select([master], [], [], 1)
            self.assertTrue(readable)
            self.assertIn(b'TTY FORWARD', os.read(master, 4096))
            capture.close()
            self.assertTrue(capture.done.wait(1))
            self.assertTrue(os.get_blocking(slave))
            self.assertTrue(os.isatty(slave))
        finally:
            capture.close()
            capture.thread.join(timeout=1)
            for descriptor in (master, slave, input_write):
                os.close(descriptor)

    def test_ui_close_cleans_up_captures_without_signalling_editor(self):
        ui = ReviewUI()
        capture = MagicMock()
        ui.editors.append((capture, {}))
        ui.close()
        capture.close.assert_called_once()
        capture.process.terminate.assert_not_called()
        capture.process.kill.assert_not_called()
        self.assertEqual(ui.editors, [])
        self.assertTrue(ui._source_task.closed)
        self.assertTrue(ui._history_task.closed)


if __name__ == '__main__':
    unittest.main()
