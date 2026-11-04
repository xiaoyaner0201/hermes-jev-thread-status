"""Foreground, credential-free, task-local test runner (host tree stays read-only)."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
p = argparse.ArgumentParser()
p.add_argument('--host', type=Path)
p.add_argument('--log', default='tests.log')
p.add_argument('pytest_args', nargs='*')
a = p.parse_args()
artifacts = ROOT / '.artifacts'
artifacts.mkdir(exist_ok=True)
home = artifacts / 'isolated-home'
home.mkdir(exist_ok=True)
scratch = artifacts / 'tmp'
scratch.mkdir(exist_ok=True)
env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(home),
       'HERMES_HOME': str(home), 'TMPDIR': str(scratch), 'TZ': 'UTC',
       'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
       'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'HERMES_DISABLE_LAZY_INSTALLS': '1'}
# No environment discovery or inherited credentials. Source and interpreter are explicit.
if a.host:
    sha = subprocess.check_output(['git', '-C', str(a.host), 'rev-parse', 'HEAD'], text=True).strip()
    if sha != 'bf4cf32dc47f72e937ad8f925a365520c8ef5e74':
        raise SystemExit('Host basis mismatch')
    env['HERMES_SOURCE'] = str(a.host.resolve())
env['PYTHONPATH'] = str(ROOT / 'scripts/synthetic_site') + os.pathsep + str(ROOT) + (os.pathsep + str(a.host.resolve()) if a.host else '')
cmd = [sys.executable, '-m', 'pytest', '-p', 'pytest_asyncio.plugin', '-q', *a.pytest_args]
result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=570)
text = 'Synthetic peers only; frozen host; no real bot/provider.\n' + result.stdout + result.stderr
(artifacts / a.log).write_text(text)
print(text, end='')
raise SystemExit(result.returncode)
