"""读取用户编辑器配置，并以参数数组启动，禁止经 shell 执行文件名。"""
import os
from pathlib import Path
import re
import shlex
import subprocess
import selectors
import stat
from threading import Event, Lock, Thread
import time
import sys
import tomllib


def config_path(explicit=None):
    if explicit:
        return Path(explicit).expanduser()
    override = os.environ.get('HERDR_TURN_REVIEW_CONFIG')
    if override:
        return Path(override).expanduser()
    directory = os.environ.get('HERDR_PLUGIN_CONFIG_DIR')
    if directory:
        return Path(directory) / 'config.toml'
    base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return base / 'herdr/plugins/config/local.herdr-turn-review/config.toml'


def settings(explicit=None):
    path = config_path(explicit).resolve()
    data = {}
    if path.exists():
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot read editor config {path}: {error}') from error
    editor = data.get('editor', {})
    if not isinstance(editor, dict):
        raise ValueError('editor must be a TOML table')
    command = editor.get('command')
    source = 'Config file'
    if command is None:
        environment = os.environ.get('VISUAL') or os.environ.get('EDITOR')
        source = 'VISUAL' if os.environ.get('VISUAL') else 'EDITOR' if os.environ.get('EDITOR') else 'Default VS Code'
        try:
            command = shlex.split(environment) if environment else ['code', '--reuse-window', '--goto', '{file}:{line}']
        except ValueError as error:
            raise ValueError(f'Invalid VISUAL/EDITOR: {error}') from error
    if not isinstance(command, list) or not command or any(not isinstance(arg, str) or not arg or '\0' in arg for arg in command):
        raise ValueError('editor.command must be a non-empty array of strings')
    terminal_default = Path(command[0]).name in ('vi', 'vim', 'nvim', 'nano', 'emacs')
    wait = editor.get('wait', terminal_default)
    if not isinstance(wait, bool):
        raise ValueError('editor.wait must be true or false')
    return {'command': command, 'wait': wait, 'config_path': str(path),
            'config_exists': path.exists(), 'source': source}


def target(file):
    operations = file['operations']
    path = file['path']
    for operation in operations:
        if operation.get('resolved_move_path'):
            path = operation['resolved_move_path']
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Cannot resolve the current file path for the editor')
    if not path.is_file():
        raise ValueError(f'Current file is missing or deleted: {path}')
    line = 1
    for operation in reversed(operations):
        match = re.search(r'^@@ -\d+(?:,\d+)? \+(\d+)', operation.get('diff', ''), re.MULTILINE)
        if match:
            line = max(1, int(match.group(1)))
            break
    return path, line


def command_for(file, explicit=None):
    request = prepare(file, explicit)
    return request['argv'], request['wait']


def prepare(file, explicit=None):
    selected = settings(explicit)
    path, line = target(file)
    command = selected['command']
    uses_file = any('{file}' in arg for arg in command)
    values = {'file': str(path), 'line': str(line)}
    # 单次扫描原始模板；插入的路径作为字面值，不再进行占位符展开。
    argv = [re.sub(r'\{(file|line)\}', lambda match: values[match.group(1)], arg) for arg in command]
    if not uses_file:
        argv.append(str(path))
    return {**selected, 'argv': argv}


def nonblocking_forward_descriptor(descriptor):
    """重开独立的非阻塞写端；dup 会共享标志，不能用于修改用户的 stderr。"""
    if descriptor is None:
        return None
    opened = None
    try:
        original = os.fstat(descriptor)
        if os.isatty(descriptor):
            path = os.ttyname(descriptor)
        elif sys.platform.startswith('linux') and stat.S_ISFIFO(original.st_mode):
            path = f'/proc/self/fd/{descriptor}'
        else:
            return None
        opened = os.open(path, os.O_WRONLY | os.O_NONBLOCK | getattr(os, 'O_NOCTTY', 0)
                         | getattr(os, 'O_CLOEXEC', 0))
        current = os.fstat(opened)
        if (original.st_dev, original.st_ino, original.st_rdev) != (current.st_dev, current.st_ino, current.st_rdev):
            raise OSError('Output destination changed')
        return opened
    except OSError:
        if opened is not None:
            os.close(opened)
        return None


class EditorProcess:
    """有界捕获：启动器退出后短暂排空输出，随后释放捕获资源。"""

    DRAIN_GRACE = 0.3
    READ_INTERVAL = 0.05

    def __init__(self, process, stream, forward_fd=None):
        self.process = process
        self.stream = stream
        self.done = Event()
        self.stop = Event()
        self.lock = Lock()
        self.tail = bytearray()
        self.forward_fd = nonblocking_forward_descriptor(forward_fd)
        self.thread = Thread(target=self._read, name='turn-review-editor-output', daemon=True)
        self.thread.start()

    def _read(self):
        selector = selectors.DefaultSelector()
        forward_selector = None
        owned_forward = self.forward_fd
        try:
            descriptor = self.stream.fileno()
            os.set_blocking(descriptor, False)
            selector.register(descriptor, selectors.EVENT_READ)
            if owned_forward is not None:
                forward_selector = selectors.DefaultSelector()
                forward_selector.register(owned_forward, selectors.EVENT_WRITE)
            exited_at = None

            def should_stop():
                nonlocal exited_at
                if self.stop.is_set():
                    return True
                if self.process.poll() is not None:
                    if exited_at is None:
                        exited_at = time.monotonic()
                    return time.monotonic() - exited_at >= self.DRAIN_GRACE
                return False

            while not should_stop():
                if not selector.select(self.READ_INTERVAL):
                    continue
                try:
                    chunk = os.read(descriptor, 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    break
                with self.lock:
                    self.tail.extend(chunk)
                    del self.tail[:-16384]
                if self.forward_fd is not None:
                    remaining = memoryview(chunk)
                    while remaining and not should_stop():
                        try:
                            written = os.write(self.forward_fd, remaining)
                            if not written:
                                self.forward_fd = None
                                break
                            remaining = remaining[written:]
                        except BlockingIOError:
                            forward_selector.select(self.READ_INTERVAL)
                        except OSError:
                            self.forward_fd = None
                            break
        except OSError:
            pass
        finally:
            selector.close()
            if forward_selector is not None:
                forward_selector.close()
            if owned_forward is not None:
                os.close(owned_forward)
            self.forward_fd = None
            self.stream.close()
            self.done.set()

    def close(self):
        """只结束输出捕获，不向编辑器进程发送信号；界面调用不等待。"""
        self.stop.set()

    def output(self):
        with self.lock:
            return bytes(self.tail).decode('utf-8', errors='replace').strip()

    def poll(self):
        status = self.process.poll()
        if status is not None and not self.done.is_set():
            return None
        return status

    def wait(self, timeout=None):
        started = time.monotonic()
        status = self.process.wait(timeout=timeout)
        drain_limit = self.DRAIN_GRACE + self.READ_INTERVAL * 2
        remaining = drain_limit if timeout is None else max(0, min(drain_limit, timeout - (time.monotonic() - started)))
        self.done.wait(remaining)
        return status


def launch(argv, cwd):
    process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True)
    return EditorProcess(process, process.stdout)


def run_terminal(argv, cwd):
    # 独立 PTY 让 stderr 仍是终端；一边转发到真实终端，一边保留错误尾部。
    import fcntl
    import pty
    import termios
    master, slave = pty.openpty()
    try:
        try:
            destination = sys.stderr.fileno()
            size = fcntl.ioctl(destination, termios.TIOCGWINSZ, b'\0' * 8)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
        except (AttributeError, OSError, ValueError):
            destination = None
        process = subprocess.Popen(argv, cwd=cwd, stderr=slave)
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    capture = EditorProcess(process, os.fdopen(master, 'rb', buffering=0), destination)
    try:
        return capture.wait(), capture.output()
    finally:
        capture.close()
