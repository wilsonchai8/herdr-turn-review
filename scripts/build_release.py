#!/usr/bin/env python3
"""构建无需第三方依赖的插件源码包及 SHA-256 校验文件。"""
import argparse
import gzip
import hashlib
from pathlib import Path
import tarfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.1.0'


def build_release(output):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    paths = [ROOT / 'README.md', ROOT / 'README.zh-CN.md', ROOT / 'LICENSE', ROOT / 'herdr-plugin.toml']
    for directory in ('bin', 'herdr_turn_review', 'docs', 'examples', 'scripts', 'tests'):
        paths.extend(path for path in (ROOT / directory).rglob('*')
                     if path.is_file() and '__pycache__' not in path.parts
                     and path.relative_to(ROOT).as_posix() != 'docs/development-log.md'
                     and path.suffix not in ('.pyc', '.pyo'))
    with output.open('wb') as raw:
        with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode='w') as archive:
                for path in sorted(paths):
                    relative = path.relative_to(ROOT)
                    info = archive.gettarinfo(str(path), arcname=f'herdr-turn-review-{VERSION}/{relative.as_posix()}')
                    info.uid = info.gid = 0
                    info.uname = info.gname = ''
                    info.mtime = 0
                    info.mode = 0o755 if relative.as_posix() == 'bin/herdr-turn-review' else 0o644
                    with path.open('rb') as content:
                        archive.addfile(info, content)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_name(output.name + '.sha256').write_text(f'{digest}  {output.name}\n')
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / f'herdr-turn-review-{VERSION}.tar.gz')
    args = parser.parse_args()
    digest = build_release(args.output)
    print(f'{digest}  {args.output}')


if __name__ == '__main__':
    main()
