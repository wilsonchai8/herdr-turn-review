"""herdr 宿主检查和显式安装入口；所有命令以参数数组执行。"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = 'local.herdr-turn-review'


def call(binary, arguments):
    try:
        result = subprocess.run([binary, *arguments], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'error': str(error)}
    if result.returncode:
        return {'ok': False, 'error': result.stderr.strip() or result.stdout.strip() or f'exit {result.returncode}'}
    return {'ok': True, 'output': result.stdout.strip()}


def check_host():
    checks = []
    report = {'ok': False, 'plugin_root': str(ROOT), 'binary': None, 'pane_id': None, 'checks': checks}

    def check(name, ok, message):
        checks.append({'name': name, 'ok': ok, 'message': message})

    try:
        manifest = tomllib.loads((ROOT / 'herdr-plugin.toml').read_text())
        launcher = ROOT / 'bin/herdr-turn-review'
        valid = manifest.get('id') == PLUGIN_ID and launcher.is_file() and os.access(launcher, os.X_OK)
        check('plugin_files', valid, 'Manifest and executable launcher are valid' if valid else 'Invalid manifest ID or launcher permissions')
    except (OSError, ValueError) as error:
        check('plugin_files', False, str(error))
    binary = os.environ.get('HERDR_BIN_PATH') or shutil.which('herdr')
    report['binary'] = binary
    if not binary:
        check('herdr_binary', False, 'herdr not found; run in a herdr terminal or set HERDR_BIN_PATH')
        return report
    version = call(binary, ['--version'])
    match = re.search(r'\bherdr (\d+)\.(\d+)\.(\d+)(?:\s|$)', version.get('output', ''))
    supported = bool(match and tuple(map(int, match.groups())) >= (0, 9, 0))
    check('herdr_version', supported, version.get('output') or version.get('error', 'Cannot determine herdr version'))
    inside = os.environ.get('HERDR_ENV') == '1'
    check('herdr_context', inside, 'Running inside herdr' if inside else 'Run in a herdr-managed terminal to access the focused session')
    if not inside or not supported:
        return report
    from .binding import action_pane
    try:
        focused = action_pane()
    except ValueError as error:
        check('host_connection', False, str(error))
        return report
    current = call(binary, ['pane', 'get', focused] if focused else ['pane', 'current', '--current'])
    if not current['ok']:
        check('host_connection', False, current['error'])
        return report
    try:
        payload = json.loads(current['output'])
        pane_id = payload['result']['pane']['pane_id']
        if not isinstance(pane_id, str) or not pane_id:
            raise ValueError('empty pane id')
    except (ValueError, KeyError, TypeError) as error:
        check('host_connection', False, f'Invalid current pane response: {error}')
        return report
    report['pane_id'] = pane_id
    check('host_connection', True, f'Connected to pane {pane_id}')
    report['ok'] = all(check['ok'] for check in checks)
    return report


def configure_host(install=False, open_pane=False, project=None, source=None):
    report = check_host()
    report['actions'] = []
    if not report['ok'] or not (install or open_pane):
        return report
    binary = report['binary']
    project = Path(project or Path.cwd()).resolve()
    if not project.is_dir():
        report['ok'] = False
        report['actions'].append({'name': 'project', 'ok': False, 'error': 'Project directory does not exist'})
        return report
    if source is not None:
        source = Path(source).resolve()
        if not source.is_file():
            report['ok'] = False
            report['actions'].append({'name': 'source', 'ok': False, 'error': 'Session file does not exist'})
            return report
    if install:
        result = call(binary, ['plugin', 'link', str(ROOT)])
        report['actions'].append({'name': 'link', **result})
        if not result['ok']:
            report['ok'] = False
            return report
    if install or open_pane:
        listing = call(binary, ['plugin', 'list', '--json'])
        try:
            # herdr list 使用 JSON envelope；只接受可确认 ID 与根目录的记录。
            plugins = json.loads(listing.get('output', ''))['result']['plugins']
            linked = any(plugin.get('plugin_id') == PLUGIN_ID and plugin.get('enabled') is not False and
                         isinstance(plugin.get('plugin_root'), str) and
                         Path(plugin['plugin_root']).resolve() == ROOT for plugin in plugins if isinstance(plugin, dict))
        except (ValueError, KeyError, TypeError):
            linked = False
        if not linked:
            report['ok'] = False
            report['actions'].append({'name': 'verify_link', 'ok': False,
                                      'error': listing.get('error') or 'Cannot confirm registration of this directory; use --install or check herdr plugin list --json'})
            return report
        report['actions'].append({'name': 'verify_link', 'ok': True})
    if open_pane:
        binding = None
        if source is None:
            from .binding import codex_agent
            try:
                binding = codex_agent(binary, report['pane_id'])
            except ValueError as error:
                report['ok'] = False
                report['actions'].append({'name': 'bind_codex', 'ok': False, 'error': str(error)})
                return report
            if binding['cwd']:
                project = Path(binding['cwd']).resolve()
            report['actions'].append({'name': 'bind_codex', 'ok': True, **binding})
        arguments = ['plugin', 'pane', 'open', '--plugin', PLUGIN_ID, '--entrypoint', 'review',
                     '--placement', 'overlay',
                     '--cwd', str(project), '--focus']
        if source:
            arguments.extend(['--env', f'HERDR_TURN_REVIEW_SOURCE={source}'])
        if binding:
            arguments.extend(['--env', f"HERDR_TURN_REVIEW_PANE={binding['pane_id']}"])
            if binding['terminal_id']:
                arguments.extend(['--env', f"HERDR_TURN_REVIEW_TERMINAL={binding['terminal_id']}"])
        result = call(binary, arguments)
        if result['ok']:
            try:
                opened = json.loads(result['output'])['result']['plugin_pane']['pane']['pane_id']
                if not isinstance(opened, str) or not opened:
                    raise ValueError('empty pane id')
                result['pane_id'] = opened
            except (ValueError, KeyError, TypeError):
                result = {'ok': False, 'error': 'Open command returned without a confirmed overlay ID; check existing windows before opening again',
                          'output': result.get('output', '')}
        report['actions'].append({'name': 'open', **result})
        report['ok'] = result['ok']
    return report
