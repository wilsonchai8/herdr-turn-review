import argparse
import json
import math
from pathlib import Path
import sys
import time

from .claude import parse_session, reader_for


def render_text(report, summary=False, previous=None):
    """首次展示全量，后续只展示新增操作、输入与状态变化。"""
    old_turns = {t['id']: t for t in previous['turns']} if previous else {}
    if previous is None or previous['session'] != report['session']:
        print(f"会话 {report['session']['id'] or '(未知)'}")
    for t in report['turns']:
        old = old_turns.get(t['id'])
        if old == t:
            continue
        print(f"\n轮次 {t['id']} [{t['status']}]")
        if not summary:
            for text in t['inputs'][len(old['inputs']) if old else 0:]:
                print(f'输入: {text}')
        if not t['events'] and old is None:
            print('  无已确认的文件修改')
        if not t['events'] and not summary:
            for answer in t.get('answers', [])[len(old.get('answers', [])) if old else 0:]:
                print(f'AI 回答: {answer}')
        for event in t['events'][len(old['events']) if old else 0:]:
            for op in event['operations']:
                location = f" (记录行 {event['line']})" if event['line'] is not None else ''
                print(f"  {op['type']} {op['resolved_path'] or op['path']}{location}")
                if op['move_path']:
                    print(f"    移动到 {op['resolved_move_path'] or op['move_path']}")
                if not summary:
                    print(op['diff'])
    old_count = len(previous['diagnostics']) if previous else 0
    if len(report['diagnostics']) > old_count:
        print(f"\n新增诊断: {len(report['diagnostics']) - old_count} 条（使用 --format json 查看详情）")


def select_turn(report, identifier):
    if identifier:
        report['turns'] = [t for t in report['turns'] if t['id'] == identifier]
    return report


def watch(args):
    reader = reader_for(args.source, paged=False)
    previous = None
    missing = False
    try:
        while True:
            try:
                update = reader.poll(changes_only=True)
            except OSError as error:
                if not missing:
                    print(f'读取失败，等待恢复: {error}', file=sys.stderr, flush=True)
                missing = True
            else:
                missing = False
                if update['report'] is None:
                    time.sleep(args.interval)
                    continue
                report = select_turn(update['report'], args.turn)
                if update['reset']:
                    previous = None
                if report != previous:
                    if args.format == 'json':
                        # JSONL 快照；消费者以 generation 和整份 report 替换旧状态。
                        print(json.dumps({'type': 'snapshot', **update}, ensure_ascii=False), flush=True)
                    else:
                        if update['reset']:
                            print(f"\n文件已重载: {update['reset']}")
                        render_text(report, args.summary, previous)
                        sys.stdout.flush()
                    previous = report
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return


def main():
    parser = argparse.ArgumentParser(description='按轮次查看 Codex 文件修改，忽略 shell 操作。')
    parser.add_argument('source', type=Path, help='rollout JSONL 文件')
    parser.add_argument('--format', choices=['text', 'json'], default='text')
    parser.add_argument('--turn', help='仅展示指定 turn_id')
    parser.add_argument('--summary', action='store_true', help='隐藏代码 diff')
    parser.add_argument('--watch', action='store_true', help='持续读取追加内容，Ctrl+C 退出')
    parser.add_argument('--interval', type=float, default=1.0, help='轮询间隔秒数，默认 1')
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error('--interval 必须是大于 0 的有限数值')
    if args.watch:
        watch(args)
        return
    try:
        report = parse_session(args.source)
    except OSError as error:
        parser.error(str(error))
    select_turn(report, args.turn)
    if args.turn and not report['turns']:
        parser.error('没有找到该 turn_id')
    if args.format == 'json':
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    render_text(report, args.summary)


if __name__ == '__main__':
    main()
