"""Frozen current-host native acceptance; production activation is NOT exercised."""
import os
import subprocess
import pytest

HOST = os.getenv('HERMES_SOURCE')
CURRENT = bool(HOST and subprocess.check_output(['git', '-C', HOST, 'rev-parse', 'HEAD'], text=True).strip()
               == 'bf4cf32dc47f72e937ad8f925a365520c8ef5e74')
pytestmark = pytest.mark.skipif(not CURRENT, reason='current frozen reload host only')


def test_native_gateway_force_reload_then_ordinary_admission(tmp_path):
    from test_gateway_smoke import test_real_gateway_synthetic_discord_and_provider
    test_real_gateway_synthetic_discord_and_provider(tmp_path, 'reload', False)
