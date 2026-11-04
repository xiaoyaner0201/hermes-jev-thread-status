"""Regression: startup must survive the production gateway's multiplex_profiles mode.

Found live on 2026-10-23: the Discord platform factory runs inside the adapter connect task, outside
any turn scope. With ``multiplex_profiles: true`` the host flips ``get_secret`` to fail closed, so the
unscoped ``TYPESAFE_API_KEY`` read raised ``UnscopedSecretError``; ``_boot`` swallowed it as
``startup_failed`` and the consumer never existed — hooks loaded, prompt section rendered, but no
title ever changed. Real host secret_scope + launch policy; no network, scratch HERMES_HOME only.
"""
import logging
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

HOST = os.getenv('HERMES_SOURCE')
pytestmark = pytest.mark.skipif(not HOST, reason='explicit frozen HERMES_SOURCE required')
ROOT = Path(__file__).resolve().parents[1]
KEY = 'TYPESAFE_API_KEY'
FAKE = 'synthetic-jev-token-0001'


class Native:
    def add_listener(self, *_):
        pass

    def remove_listener(self, *_):
        pass

    def is_ready(self):
        return True

    def get_channel(self, _):
        return None


@pytest.fixture
def multiplexed(tmp_path, monkeypatch):
    from agent import secret_scope
    home = tmp_path / 'home'
    data = home / 'plugin_data' / 'discord-thread-status'
    data.mkdir(parents=True)
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.delenv(KEY, raising=False)
    previous = secret_scope.is_multiplex_active()
    secret_scope.set_multiplex_active(True)
    yield home, data
    secret_scope.set_multiplex_active(previous)


def runtime_for_home(home):
    data = Path(home) / 'plugin_data' / 'discord-thread-status'
    data.mkdir(parents=True, exist_ok=True)
    return runtime_for(data)


def runtime_for(data):
    from thread_status.config import load
    from thread_status.integration import Runtime
    from thread_status.operations import parse_operations
    vocabulary = data.parent.parent / 'vocabulary.yaml'
    shutil.copy(ROOT / 'examples' / 'discord.yaml', vocabulary)
    ops = parse_operations({'enabled': True, 'title_updates': True, 'jev_enabled': True})
    return Runtime(load(str(vocabulary)), ops, data)


async def boot(rt):
    rt.factory(Native(), SimpleNamespace())
    await rt.boot_task
    try:
        return rt.consumer is not None, dict(rt.diagnostics)
    finally:
        if rt.consumer and rt.consumer.worker:
            rt.consumer.worker.cancel()
        if rt.store:
            rt.store.close()


def test_unscoped_read_fails_closed_under_multiplex(multiplexed):
    # Pins the host contract this regression depends on.
    from agent.secret_scope import UnscopedSecretError, get_secret
    with pytest.raises(UnscopedSecretError):
        get_secret(KEY)


@pytest.mark.asyncio
async def test_boot_reads_launch_profile_dotenv_under_multiplex(multiplexed, caplog):
    home, data = multiplexed
    (home / '.env').write_text(f'{KEY}={FAKE}\n')
    rt = runtime_for(data)
    started, diagnostics = await boot(rt)
    assert started, diagnostics
    assert 'startup_failed' not in diagnostics and 'missing_typesafe_api_key' not in diagnostics
    assert (data / 'status.json').exists()


@pytest.mark.asyncio
async def test_boot_keeps_launch_env_injected_key_under_multiplex(multiplexed, monkeypatch):
    # systemd/op-run style: the launch profile's key lives only in the process env.
    _, data = multiplexed
    from tui_gateway import launch_profile_policy
    monkeypatch.setattr(launch_profile_policy, '_snapshot', {KEY: FAKE})
    started, diagnostics = await boot(runtime_for(data))
    assert started and 'missing_typesafe_api_key' not in diagnostics, diagnostics


@pytest.mark.asyncio
async def test_missing_key_degrades_without_startup_failure(multiplexed, monkeypatch):
    _, data = multiplexed
    from tui_gateway import launch_profile_policy
    monkeypatch.setattr(launch_profile_policy, '_snapshot', {})
    started, diagnostics = await boot(runtime_for(data))
    assert started, diagnostics
    assert diagnostics.get('missing_typesafe_api_key') == 1 and 'startup_failed' not in diagnostics


@pytest.mark.asyncio
async def test_secondary_profile_never_borrows_launch_env(multiplexed, monkeypatch, tmp_path):
    home, _ = multiplexed
    from tui_gateway import launch_profile_policy
    monkeypatch.setattr(launch_profile_policy, '_snapshot', {KEY: 'launch-only-value'})
    secondary = tmp_path / 'secondary'
    data = secondary / 'plugin_data' / 'discord-thread-status'
    data.mkdir(parents=True)
    rt = runtime_for(data)
    assert rt._profile_secret(KEY) is None
    (secondary / '.env').write_text(f'{KEY}=secondary-value\n')
    assert rt._profile_secret(KEY) == 'secondary-value'


@pytest.mark.asyncio
async def test_startup_failure_is_logged_without_detail(multiplexed, monkeypatch, caplog):
    _, data = multiplexed
    rt = runtime_for(data)
    def boom(_name):
        raise RuntimeError('secret-bearing detail must not be logged')
    monkeypatch.setattr(rt, '_profile_secret', boom)
    with caplog.at_level(logging.WARNING, logger='thread_status.integration'):
        started, diagnostics = await boot(rt)
    assert not started and diagnostics.get('startup_failed') == 1
    assert 'RuntimeError' in caplog.text and 'secret-bearing' not in caplog.text


@pytest.mark.parametrize('own_is_launch', [True, False])
@pytest.mark.asyncio
async def test_ambient_foreign_scope_is_never_trusted(multiplexed, monkeypatch, tmp_path, own_is_launch):
    # A bound scope for ANOTHER profile must not answer this runtime's read, either way.
    import asyncio
    from gateway.run import _profile_runtime_scope
    from agent.secret_scope import get_secret
    from tui_gateway import launch_profile_policy
    home, _ = multiplexed
    monkeypatch.setattr(launch_profile_policy, '_snapshot', {})
    (home / '.env').write_text(f'{KEY}=launch-value\n')
    secondary = tmp_path / 'profiles' / 'other'
    secondary.mkdir(parents=True)
    (secondary / '.env').write_text(f'{KEY}=secondary-value\n')
    own, foreign = (home, secondary) if own_is_launch else (secondary, home)
    expected = 'launch-value' if own_is_launch else 'secondary-value'
    rt = runtime_for_home(own)
    with _profile_runtime_scope(foreign, hydrate_secrets=False):
        before = get_secret(KEY)
        assert before != expected
        assert await asyncio.to_thread(rt._profile_secret, KEY) == expected
        assert get_secret(KEY) == before  # the caller's scope is untouched


def test_read_installs_no_terminal_policy_and_logs_nothing(multiplexed, monkeypatch, caplog):
    # Binding a full runtime scope built terminal policy, whose failure log carries a path and
    # message. A credential read must be secret-only.
    from tui_gateway import launch_profile_policy
    import tools.terminal_scope as terminal_scope
    home, data = multiplexed
    monkeypatch.setattr(launch_profile_policy, '_snapshot', {})
    (home / '.env').write_text(f'{KEY}={FAKE}\n')
    (home / 'config.yaml').write_text('terminal:\n  ssh_key: "SYNTHETIC_PRIVATE_YAML\n')
    def refuse(*_a, **_k):
        raise AssertionError('terminal policy must not be built for a credential read')
    monkeypatch.setattr(terminal_scope, 'build_profile_terminal_scope', refuse)
    rt = runtime_for(data)
    with caplog.at_level(logging.DEBUG):
        assert rt._profile_secret(KEY) == FAKE
    assert 'SYNTHETIC_PRIVATE_YAML' not in caplog.text and FAKE not in caplog.text


def test_single_profile_host_keeps_plain_read(multiplexed, monkeypatch):
    from agent import secret_scope
    _, data = multiplexed
    secret_scope.set_multiplex_active(False)
    monkeypatch.setenv(KEY, FAKE)
    assert runtime_for(data)._profile_secret(KEY) == FAKE


@pytest.mark.asyncio
async def test_activation_between_mode_check_and_read_still_boots(multiplexed, monkeypatch):
    # Single-profile at the check, multiplex activated before the plain read. The read must
    # fall through to the own-home binding instead of failing startup closed until the next restart.
    from agent import secret_scope
    from tui_gateway import launch_profile_policy
    home, data = multiplexed
    monkeypatch.setattr(launch_profile_policy, '_snapshot', {})
    (home / '.env').write_text(f'{KEY}={FAKE}\n')
    secret_scope.set_multiplex_active(False)
    real = secret_scope.get_secret
    calls = []
    def activating_read(name, *args):
        calls.append(secret_scope.is_multiplex_active())
        if len(calls) == 1:
            secret_scope.set_multiplex_active(True)  # another thread activates inside the window
        return real(name, *args)
    monkeypatch.setattr(secret_scope, 'get_secret', activating_read)
    started, diagnostics = await boot(runtime_for(data))
    assert calls[0] is False and len(calls) == 2
    assert started and 'startup_failed' not in diagnostics and 'missing_typesafe_api_key' not in diagnostics, diagnostics
