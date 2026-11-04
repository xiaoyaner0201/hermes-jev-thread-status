"""Narrow acceptance runner for the frozen reload-recovery host, not the old suite pin."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
HOST = Path(os.environ.get('HERMES_SOURCE') or sys.exit('set HERMES_SOURCE to the Hermes checkout'))
SHA = 'bf4cf32dc47f72e937ad8f925a365520c8ef5e74'
if subprocess.check_output(['git', '-C', str(HOST), 'rev-parse', 'HEAD'], text=True).strip() != SHA:
    raise SystemExit('Current host basis mismatch')
art = ROOT / '.artifacts/current-host'
home, scratch = art / 'home', art / 'tmp'
for path in (home, scratch):
    path.mkdir(parents=True, exist_ok=True)
env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(home), 'HERMES_HOME': str(home),
       'TMPDIR': str(scratch), 'TZ': 'UTC', 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
       'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'HERMES_DISABLE_LAZY_INSTALLS': '1',
       'HERMES_SOURCE': str(HOST),
       'PYTHONPATH': os.pathsep.join(map(str, (ROOT / 'scripts/synthetic_site', ROOT, HOST)))}
args = sys.argv[1:] or ['tests/test_reload_recovery.py', 'tests/test_reload_lifecycle.py', 'tests/test_current_reload_gateway.py']
result = subprocess.run([sys.executable, *(['-O'] if sys.flags.optimize else []), '-m', 'pytest', '-p', 'pytest_asyncio.plugin', '-q', *args],
                        cwd=ROOT, env=env, capture_output=True, text=True, timeout=560)
text = f'SYNTHETIC ONLY; frozen host {SHA}; isolated HOME; loopback only.\n' + result.stdout + result.stderr
(art / 'tests.log').write_text(text)
print(text, end='')
raise SystemExit(result.returncode)
