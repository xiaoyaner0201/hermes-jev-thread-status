"""Build and install only into task-local artifacts, with no index/global install."""
import hashlib
import json

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
art = ROOT / '.artifacts'
dist = art / 'dist'
target = art / 'wheel-install'
home = art / 'package-home'
for path in (dist, target, home):
    path.mkdir(parents=True, exist_ok=True)
env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(home), 'HERMES_HOME': str(home),
       'TMPDIR': str(art), 'PYTHONDONTWRITEBYTECODE': '1', 'HERMES_DISABLE_LAZY_INSTALLS': '1',
       'PIP_DISABLE_PIP_VERSION_CHECK': '1', 'PIP_NO_INDEX': '1'}
logs = []

def run(command, *, cwd=ROOT, child_env=env):
    result = subprocess.run(command, cwd=cwd, env=child_env, capture_output=True, text=True, timeout=120)
    logs.append(result.stdout + result.stderr)
    (art / 'package.log').write_text('\n'.join(logs))
    print(result.stdout + result.stderr, end='')
    if result.returncode:
        raise SystemExit(result.returncode)

run([sys.executable, '-m', 'pip', 'wheel', '.', '--no-deps', '--no-build-isolation', '--no-index', '--wheel-dir', str(dist)])
wheel = next(dist.glob('hermes_jev_thread_status-0.1.0-*.whl'))
run([sys.executable, '-m', 'pip', 'install', '--no-deps', '--no-index', '--upgrade', '--target', str(target), str(wheel)])
# Verification deliberately has no source repo on PYTHONPATH and a different cwd.
verify_env = {**env, 'PYTHONPATH': str(target)}
run([sys.executable, str(ROOT / 'scripts/verify_wheel.py'), str(target)], cwd=home, child_env=verify_env)
evidence = {'wheel': str(wheel), 'sha256': hashlib.sha256(wheel.read_bytes()).hexdigest(), 'task_local_install': str(target)}
(art / 'package-evidence.json').write_text(json.dumps(evidence, indent=2))
print(json.dumps(evidence, indent=2))
