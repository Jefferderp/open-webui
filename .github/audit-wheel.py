"""Verify the fork's published wheel without installing or executing it."""
import configparser
import datetime
import email
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile


def require(condition, message):
    if not condition:
        raise SystemExit(message)


directory = Path(sys.argv[1])
repo = os.environ['GH_REPO']
version = Path('FORK_VERSION').read_text().strip()
require(re.fullmatch(r'\d+\.\d+\.\d+\+queue\.\d+', version, re.ASCII), 'Invalid fork version')
tag = 'v' + version.replace('+', '-')
wheel = f'open_webui-{version}-py3-none-any.whl'
release = json.loads(subprocess.check_output(['gh', 'api', f'repos/{repo}/releases/latest']))
require(release['tag_name'] == tag and not release['draft'] and not release['prerelease'],
        'Latest stable release does not match FORK_VERSION')
require([a['name'] for a in release['assets'] if a['name'].endswith('.whl')] == [wheel],
        'Expected exactly one matching wheel')
sha = subprocess.check_output(['git', 'rev-parse', '--verify', f'refs/tags/{tag}^{{commit}}'], text=True).strip()
subprocess.run(['git', 'merge-base', '--is-ancestor', sha, 'HEAD'], check=True)
require(subprocess.check_output(['git', 'show', f'{sha}:FORK_VERSION']).decode().strip() == version,
        'Tagged fork version mismatch')

subprocess.run(['gh', 'release', 'download', tag, '--repo', repo, '--pattern', wheel, '--pattern', 'SHA256SUMS'],
               cwd=directory, check=True, stdout=sys.stderr)


def check_digest(name):
    asset, = [a for a in release['assets'] if a['name'] == name]
    with (directory / name).open('rb') as stream:
        value = hashlib.file_digest(stream, 'sha256').hexdigest()
    require(asset['digest'] == f'sha256:{value}', f'GitHub digest mismatch: {name}')
    return value


check_digest('SHA256SUMS')
digest = check_digest(wheel)
require((directory / 'SHA256SUMS').read_bytes() == f'{digest}  {wheel}\n'.encode(), 'Invalid SHA256SUMS')

with zipfile.ZipFile(directory / wheel) as archive:
    require(len(archive.namelist()) == len(set(archive.namelist())), 'Duplicate ZIP member')
    require(archive.testzip() is None, 'Bad ZIP member')
    info = f'open_webui-{version}.dist-info'
    metadata = email.message_from_bytes(archive.read(f'{info}/METADATA'))
    require(metadata['Name'] == 'open-webui' and metadata['Version'] == version, 'Wrong wheel metadata')
    scripts = configparser.ConfigParser(interpolation=None)
    scripts.optionxform = str
    scripts.read_string(archive.read(f'{info}/entry_points.txt').decode())
    require(not scripts.defaults(), 'Unexpected entry point defaults')
    require(scripts['console_scripts']['open-webui'] == 'open_webui:app', 'Unexpected CLI entry point')
    require(archive.getinfo('open_webui/frontend/index.html').file_size > 0, 'Empty frontend')
    module = 'open_webui/utils/fork_queue.py'
    require(archive.read(module) == subprocess.check_output(['git', 'show', f'{sha}:backend/{module}']),
            'Fork queue module differs from tagged source')

url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}"
date = datetime.datetime.now(datetime.timezone.utc).date()
print(f"""# Published Open WebUI wheel integrity check

[Verified on {date} UTC]({url}/actions/runs/{os.environ['GITHUB_RUN_ID']}) · [{tag}]({url}/releases/tag/{tag}) · [source `{sha}`]({url}/commit/{sha})

- Wheel: `{wheel}`
- SHA-256: `{digest}` — matches the published `SHA256SUMS`; both assets match GitHub's SHA-256 digests.
- Passed: archive integrity, package name and version, `open-webui` CLI entry point and bundled frontend.
- Passed: tagged release ancestry and version; `fork_queue.py` matches the tagged source byte for byte.""")
