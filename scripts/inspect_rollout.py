#!/usr/bin/env python3
"""只读检查 Codex JSONL 格式；输出统计，不输出用户输入或文件内容。"""
import argparse
from collections import Counter
import json
from pathlib import Path


def inspect(paths):
    counts = Counter()
    versions = Counter()
    shapes = Counter()
    statuses = Counter()
    issues = []
    file_count = 0
    for path in paths:
        file_count += 1
        with path.open('rb') as stream:
            for number, line in enumerate(stream, 1):
                # 活跃文件的尾行可能仍在写入，留待下次读取。
                if not line.endswith(b'\n'):
                    counts['unterminated_lines'] += 1
                    continue
                try:
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        raise ValueError('record must be an object')
                except (ValueError, UnicodeDecodeError):
                    issues.append({'file': str(path), 'line': number, 'kind': 'invalid_record'})
                    continue
                payload = record.get('payload')
                if not isinstance(payload, dict):
                    counts['other_payloads'] += 1
                    continue
                kind = record.get('type')
                subtype = payload.get('type')
                counts[f'{kind}/{subtype or "-"}'] += 1
                if kind == 'session_meta':
                    versions[str(payload.get('cli_version', 'unknown'))] += 1
                item = payload.get('item')
                if kind != 'event_msg' or subtype != 'item_completed' or not isinstance(item, dict):
                    continue
                if item.get('type') != 'FileChange':
                    continue
                counts['file_change_events'] += 1
                statuses[str(item.get('status', 'unknown'))] += 1
                if not payload.get('turn_id'):
                    counts['file_change_missing_turn_id'] += 1
                changes = item.get('changes')
                if not isinstance(changes, dict):
                    counts['file_change_invalid_changes'] += 1
                    continue
                for change in changes.values():
                    if not isinstance(change, dict):
                        counts['invalid_change'] += 1
                        continue
                    shape = f'{change.get("type", "unknown")}:{",".join(sorted(change))}'
                    shapes[shape] += 1
    return {
        'files': file_count,
        'records': dict(sorted(counts.items())),
        'cli_versions': dict(sorted(versions.items())),
        'file_change_statuses': dict(sorted(statuses.items())),
        'change_shapes': dict(sorted(shapes.items())),
        'issues': issues,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='一个 JSONL 文件或会话目录')
    args = parser.parse_args()
    if not args.source.exists():
        parser.error('source does not exist')
    paths = sorted(args.source.rglob('*.jsonl')) if args.source.is_dir() else [args.source]
    print(json.dumps(inspect(paths), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
