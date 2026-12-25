"""Offline integration test for the exact merge used on both hosted runners."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class SyncTest(unittest.TestCase):
    def test_reproducible_merge_and_conflict(self):
        script = Path('.github/sync-release.sh').resolve()
        self.assertTrue(script.exists(), 'missing release merge script')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = dict(os.environ, GIT_ALLOW_PROTOCOL='file', GIT_CONFIG_GLOBAL=os.devnull)

            def run(*args, check=True):
                return subprocess.run(args, cwd=root, env=env, capture_output=True, text=True, check=check)

            def git(*args):
                return run('git', *args).stdout.strip()

            git('init', '-b', 'upstream')
            git('config', 'user.name', 'Bot')
            git('config', 'user.email', 'test@example.org')
            git('config', f'url.{root.as_uri()}.insteadOf', 'https://github.com/open-webui/open-webui.git')
            package = root / 'package.json'
            package.write_text('{"version":"1.0.0"}')
            app = root / 'app'
            app.write_text('base\n')
            deleted = root / '.github/workflows/docker.yaml'
            deleted.parent.mkdir(parents=True)
            deleted.write_text('old')
            git('add', '.')
            git('commit', '-m', 'base')
            git('branch', 'queue')
            workflow = root / '.github/workflows/publish.yml'
            deleted.write_text('modified upstream')
            workflow.write_text('upstream')
            package.write_text('{"version":"1.1.0"}')
            git('add', '.')
            git('commit', '-m', 'stable')
            git('tag', 'v1.1.0')
            app.write_text('conflict\n')
            package.write_text('{"version":"1.2.0"}')
            git('commit', '-am', 'conflict')
            git('tag', 'v1.2.0')
            git('checkout', 'queue')
            git('rm', '.github/workflows/docker.yaml')
            workflow.parent.mkdir(parents=True, exist_ok=True)
            workflow.write_text('fork')
            app.write_text('custom\n')
            version = root / 'FORK_VERSION'
            version.write_text('1.0.0+queue.2\n')
            git('add', '.')
            git('commit', '-m', 'custom')
            base = git('rev-parse', 'HEAD')
            for _ in range(2):
                git('checkout', '--detach', base)
                result = run('bash', script, 'v1.1.0', '1798150000', check=False)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(version.read_text().strip(), '1.1.0+queue.1')
                self.assertEqual(workflow.read_text(), 'fork')
                self.assertFalse(deleted.exists())
                self.assertEqual(app.read_text(), 'custom\n')
                self.assertEqual(git('rev-parse', 'HEAD^2'), git('rev-parse', 'v1.1.0'))
                sha = git('rev-parse', 'HEAD')
                if _ == 0:
                    expected = sha
                self.assertEqual(sha, expected)
            for tag in ['v1.1.0', 'v1.0.0']:
                run('bash', script, tag, '1798150001')
                self.assertEqual(git('rev-parse', 'HEAD'), expected)
            for tag in ['v1.2.0-rc1', 'v1.2.0']:
                self.assertNotEqual(run('bash', script, tag, '1798150001', check=False).returncode, 0)
                self.assertEqual(git('rev-parse', 'HEAD'), expected)
