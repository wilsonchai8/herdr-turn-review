import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('build_release', ROOT / 'scripts/build_release.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class ReleaseTest(unittest.TestCase):
    def test_reproducible_archive_and_relocated_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            first = folder / 'first.tar.gz'
            second = folder / 'second.tar.gz'
            digest = builder.build_release(first)
            self.assertEqual(builder.build_release(second), digest)
            self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), digest)
            self.assertIn(digest, first.with_name(first.name + '.sha256').read_text())
            with tarfile.open(first) as archive:
                for name in ('README.md', 'README.zh-CN.md'):
                    with archive.extractfile(f'herdr-turn-review-{builder.VERSION}/{name}') as readme:
                        self.assertEqual(readme.read(), (ROOT / name).read_bytes())
                with archive.extractfile(f'herdr-turn-review-{builder.VERSION}/LICENSE') as license_file:
                    self.assertEqual(license_file.read(), (ROOT / 'LICENSE').read_bytes())
                self.assertNotIn(f'herdr-turn-review-{builder.VERSION}/docs/development-log.md', archive.getnames())
                self.assertFalse(any('__pycache__' in name or '/dist/' in name for name in archive.getnames()))
                private_names = {'.runtime', '.aws', '.codex', '.git', '.env'}
                for name in archive.getnames():
                    self.assertFalse(private_names.intersection(Path(name).parts), name)
                for member in archive.getmembers():
                    self.assertTrue(member.isfile())
                    self.assertFalse(member.name.startswith('/') or '..' in Path(member.name).parts)
                    target = folder / 'unpacked' / member.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as source:
                        target.write_bytes(source.read())
                    target.chmod(member.mode)
            root = folder / 'unpacked' / f'herdr-turn-review-{builder.VERSION}'
            launcher = root / 'bin/herdr-turn-review'
            result = subprocess.run([str(launcher), '--help'], cwd=folder, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            sample = subprocess.run([sys.executable, '-m', 'herdr_turn_review', 'examples/demo-rollout.jsonl'],
                                    cwd=root, capture_output=True, text=True)
            self.assertEqual(sample.returncode, 0, sample.stderr)
            self.assertIn('demo-turn-2', sample.stdout)


if __name__ == '__main__':
    unittest.main()
