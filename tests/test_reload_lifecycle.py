"""Lifecycle/real flock tests; only live-resolver tests require the new frozen host."""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import weakref

import pytest
import pytest_asyncio

from test_current_reload_gateway import CURRENT
from thread_status.config import load
from thread_status.integration import Runtime
from thread_status.operations import parse_operations
from thread_status.recovery import RecoveryUnavailable
from thread_status.store import Store

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='explicit frozen host required')


class Native:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.listeners = []

    def add_listener(self, callback, event):
        self.listeners.append((callback, event))

    def remove_listener(self, callback, event):
        self.listeners.remove((callback, event))

    def is_ready(self):
        return True

    def get_channel(self, _):
        return None


@pytest_asyncio.fixture
async def runtimes(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    rows = []
    def make():
        runtime = Runtime(load(ROOT / 'examples/discord.yaml'), parse_operations({'enabled': True}),
                          home / 'plugin_data/discord-thread-status')
        runtime.writer_timeout = .15
        runtime.writer_interval = .005
        rows.append(runtime)
        return runtime
    yield make
    for runtime in rows:
        if runtime.close_task:
            await runtime.close_task
        else:
            await runtime.aclose()


def synthetic_target(runtime, monkeypatch, native=None):
    native = native or Native()
    adapter = SimpleNamespace()
    monkeypatch.setattr(runtime, '_resolve_recovery', lambda: (native, adapter, native.loop))
    return native


async def recovery_done(runtime):
    async with asyncio.timeout(2):
        while runtime.recovery_task is None:
            await asyncio.sleep(0)
        await runtime.recovery_task


@pytest.mark.asyncio
async def test_cold_boot_and_repeated_factory_are_idempotent(runtimes):
    runtime = runtimes()
    native = Native()
    runtime.factory(native, None)
    await runtime.boot_task
    for _ in range(20):
        runtime.factory(native, None)
    assert runtime.consumer.worker and len(native.listeners) == 5
    await runtime.aclose()
    runtime.factory(native, None)
    assert not native.listeners and runtime.store is None
    assert runtime.boot_task.done()


@pytest.mark.asyncio
async def test_real_writer_waits_for_slow_old_async_cleanup(runtimes, monkeypatch):
    old, fresh = runtimes(), runtimes()
    native = Native()
    old.factory(native, None)
    await old.boot_task
    entered, release = asyncio.Event(), asyncio.Event()
    close = old.title_service.aclose
    async def slow_close():
        entered.set()
        await release.wait()
        await close()
    monkeypatch.setattr(old.title_service, 'aclose', slow_close)
    old.unload()
    await entered.wait()
    assert not old.listeners and not native.listeners
    synthetic_target(fresh, monkeypatch, native)
    for _ in range(20):
        fresh.request_recovery()
    async with asyncio.timeout(1):
        while not fresh.diagnostics['reload_recovery_writer_wait']:
            await asyncio.sleep(.005)
    assert old.closed and old.store and not fresh.store
    assert len(native.listeners) == 5
    release.set()
    await recovery_done(fresh)
    await old.close_task
    assert fresh.consumer.worker and old.store is None and not old.listeners
    assert len(native.listeners) == 5
    assert fresh.diagnostics['reload_recovery_started'] == 1


@pytest.mark.asyncio
async def test_real_writer_timeout_is_bounded_and_no_lock_removal(runtimes, monkeypatch):
    runtime = runtimes()
    holder = Store(runtime.data_dir / 'state.db')
    native = synthetic_target(runtime, monkeypatch)
    try:
        runtime.request_recovery()
        await recovery_done(runtime)
        assert runtime.diagnostics['reload_recovery_writer_timeout'] == 1
        assert runtime.diagnostics['startup_failed'] == 1
        assert runtime.consumer is None and runtime.store is None and not native.listeners
        with pytest.raises(ValueError, match='^state_writer_conflict$'):
            Store(runtime.data_dir / 'state.db')
        assert (runtime.data_dir / 'state.writer.lock').exists()
    finally:
        holder.close()
    with StoreContext(runtime.data_dir / 'state.db'):
        pass


class StoreContext:
    def __init__(self, path):
        self.store = Store(path)
    def __enter__(self):
        return self.store
    def __exit__(self, *_):
        self.store.close()


@pytest.mark.parametrize('stage', ['peer', 'session_db', 'consumer_start'])
@pytest.mark.asyncio
async def test_non_lock_startup_failures_close_acquired_resources(runtimes, monkeypatch, stage):
    runtime = runtimes()
    native = Native()
    def fail(*args, **kwargs):
        raise ValueError('deliberate_non_lock_error')
    from thread_status.engine import Consumer
    import hermes_state
    consumers = []
    start = Consumer.start
    async def broken_start(consumer):
        consumers.append(consumer)
        await start(consumer)
        raise RuntimeError('deliberate_start_error')
    if stage == 'peer':
        monkeypatch.setattr(runtime, 'make_peer', fail)
    elif stage == 'session_db':
        monkeypatch.setattr(hermes_state, 'SessionDB', fail)
    else:
        monkeypatch.setattr(Consumer, 'start', broken_start)
    runtime.factory(native, None)
    await runtime.boot_task
    assert runtime.diagnostics['startup_failed'] == 1
    assert not runtime.diagnostics['reload_recovery_writer_wait']
    assert runtime.store is None and runtime.session_db is None and runtime.consumer is None
    assert not native.listeners
    assert all(c.worker is None for c in consumers)
    with StoreContext(runtime.data_dir / 'state.db'):
        pass


@pytest.mark.parametrize('action', ['unload', 'disable'])
@pytest.mark.asyncio
async def test_queued_recovery_cannot_resurrect_after_unload_or_disable(runtimes, monkeypatch, action):
    runtime = runtimes()
    native = synthetic_target(runtime, monkeypatch)
    runtime.request_recovery()
    if action == 'unload':
        runtime.unload()
    else:
        runtime.operations = replace(runtime.operations, enabled=False)
    await asyncio.sleep(.01)
    if runtime.close_task:
        await runtime.close_task
    assert runtime.boot_task is None and runtime.consumer is None and not native.listeners
    assert runtime.recovery_handle is None


@pytest.mark.asyncio
async def test_unload_cancels_recovery_waiting_on_real_writer(runtimes, monkeypatch):
    runtime = runtimes()
    holder = Store(runtime.data_dir / 'state.db')
    native = synthetic_target(runtime, monkeypatch)
    try:
        runtime.request_recovery()
        async with asyncio.timeout(1):
            while not runtime.diagnostics['reload_recovery_writer_wait']:
                await asyncio.sleep(.005)
        runtime.unload()
        await asyncio.sleep(.01)
        await runtime.close_task
        assert runtime.recovery_task.done() and runtime.boot_task.done()
        assert runtime.store is None and not native.listeners
    finally:
        holder.close()
    await asyncio.sleep(.01)
    assert runtime.consumer is None


@pytest.mark.asyncio
async def test_startup_timeout_cleans_lease_session_and_worker(runtimes, monkeypatch):
    runtime = runtimes()
    runtime.recovery_timeout = .03
    native = synthetic_target(runtime, monkeypatch)
    from thread_status.engine import Consumer
    start = Consumer.start
    async def slow(consumer):
        await start(consumer)
        await asyncio.sleep(10)
    monkeypatch.setattr(Consumer, 'start', slow)
    runtime.request_recovery()
    await recovery_done(runtime)
    assert runtime.diagnostics['reload_recovery_startup_timeout'] == 1
    assert runtime.consumer is None and runtime.store is None and runtime.session_db is None
    assert not native.listeners
    with StoreContext(runtime.data_dir / 'state.db'):
        pass


@pytest.mark.asyncio
async def test_expired_queue_and_target_change_fail_closed(runtimes, monkeypatch):
    runtime = runtimes()
    native = synthetic_target(runtime, monkeypatch)
    runtime.recovery_timeout = 0
    runtime.request_recovery()
    await asyncio.sleep(.01)
    assert runtime.diagnostics['reload_recovery_queue_timeout'] == 1
    assert not native.listeners and runtime.boot_task is None
    runtime.recovery_timeout = 1
    runtime.request_recovery()
    await asyncio.sleep(0)  # enqueue task, before it resolves again
    replacement = Native()
    monkeypatch.setattr(runtime, '_resolve_recovery', lambda: (replacement, None, replacement.loop))
    await recovery_done(runtime)
    assert runtime.diagnostics['reload_recovery_target_changed'] == 1
    assert not native.listeners and not replacement.listeners


@pytest_asyncio.fixture
async def live(runtimes, monkeypatch):
    if not CURRENT:
        pytest.skip('current frozen host only')
    import discord
    from discord.ext import commands
    from gateway.config import Platform
    from gateway.run import GatewayRunner
    import gateway.run as run
    runtime = runtimes()
    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    await bot._async_setup_hook()
    bot._ready.set()
    runner = object.__new__(GatewayRunner)
    adapter = SimpleNamespace(platform=Platform.DISCORD, _client=bot, gateway_runner=runner, _owner_profile=None)
    runner.adapters = {Platform.DISCORD: adapter}
    runner._profile_adapters = {}
    runner._primary_profile_name = 'default'
    runner._gateway_loop = bot.loop
    runner.config = SimpleNamespace(multiplex_profiles=False)
    monkeypatch.setattr(run, '_gateway_runner_ref', weakref.ref(runner))
    monkeypatch.setattr(run, '_hermes_home', runtime.home)
    yield runtime, bot, adapter, runner, run
    await runtime.aclose()
    await bot.close()


@pytest.mark.parametrize('fault,reason', [
    ('runner', 'runner_missing'), ('runner_seam', 'runner_seam_missing'),
    ('seam', 'runner_incompatible'), ('home', 'owner_home_mismatch'),
    ('missing_home', 'owner_home_mismatch'), ('profile', 'owner_profile_unsupported'),
    ('missing_profile', 'owner_profile_unsupported'), ('adapter_profile', 'adapter_owner_mismatch'),
    ('adapter_runner', 'adapter_owner_mismatch'), ('adapter', 'adapter_missing'),
    ('native', 'native_missing'), ('disconnected', 'native_disconnected'),
    ('loop', 'loop_unavailable'), ('abi', 'host_incompatible'), ('host_module', 'host_unavailable'),
])
@pytest.mark.asyncio
async def test_live_owner_security_guards_are_exercised(live, monkeypatch, fault, reason):
    runtime, bot, adapter, runner, run = live
    if fault == 'runner':
        monkeypatch.setattr(run, '_gateway_runner_ref', lambda: None)
    elif fault == 'runner_seam':
        monkeypatch.delattr(run, '_gateway_runner_ref')
    elif fault == 'seam':
        runner._authorization_adapter = lambda *args: adapter
    elif fault == 'home':
        runtime.home = runtime.home / 'other'
    elif fault == 'missing_home':
        monkeypatch.delattr(run, '_hermes_home')
    elif fault == 'profile':
        runner._primary_profile_name = 'secondary'
    elif fault == 'missing_profile':
        del runner._primary_profile_name
    elif fault == 'adapter_profile':
        adapter._owner_profile = 'secondary'
    elif fault == 'adapter_runner':
        adapter.gateway_runner = None
    elif fault == 'adapter':
        runner.adapters = {}
    elif fault == 'native':
        adapter._client = None
    elif fault == 'disconnected':
        bot._ready.clear()
    elif fault == 'loop':
        runner._gateway_loop = None
    elif fault == 'abi':
        from thread_status.recovery import HOST_SOURCES
        monkeypatch.setitem(HOST_SOURCES, 'gateway/run.py', 'deliberately-unsupported-source')
    elif fault == 'host_module':
        monkeypatch.delitem(sys.modules, 'gateway.authz_mixin')
    with pytest.raises(RecoveryUnavailable, match='^' + reason + '$'):
        runtime._resolve_recovery()
    runtime.request_recovery()
    await asyncio.sleep(0)
    assert runtime.boot_task is None and runtime.recovery_task is None
    assert runtime.diagnostics['reload_recovery_' + reason] == 1


@pytest.mark.asyncio
async def test_resolver_ignores_ambient_other_profile_context(live):
    runtime, bot, adapter, runner, _ = live
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    token = set_hermes_home_override(runtime.home / 'profiles/other')
    try:
        assert runtime._resolve_recovery() == (bot, adapter, bot.loop)
        await asyncio.to_thread(runtime.request_recovery)
        await recovery_done(runtime)
        assert runtime.consumer.worker and len(runtime.listeners) == 5
    finally:
        reset_hermes_home_override(token)


@pytest.mark.asyncio
async def test_no_runner_module_is_imported_as_recovery_side_effect(runtimes, monkeypatch):
    runtime = runtimes()
    monkeypatch.delitem(sys.modules, 'gateway.run', raising=False)
    runtime.request_recovery()
    assert 'gateway.run' not in sys.modules
    assert runtime.native is None and runtime.boot_task is None


@pytest.mark.asyncio
async def test_ambiguous_live_runner_fails_closed(live, monkeypatch):
    from types import ModuleType
    runtime, bot, adapter, runner, run = live
    other = object.__new__(type(runner))
    main = ModuleType('__main__')
    main.__file__ = run.__file__
    main._gateway_runner_ref = weakref.ref(other)
    monkeypatch.setitem(sys.modules, '__main__', main)
    runtime.request_recovery()
    assert runtime.diagnostics['reload_recovery_runner_ambiguous'] == 1
    assert runtime.recovery_task is None


@pytest.mark.asyncio
async def test_disconnected_register_can_recover_on_later_trusted_admission(live):
    runtime, bot, _, _, _ = live
    bot._ready.clear()
    runtime.request_recovery()
    assert runtime.recovery_task is None
    bot._ready.set()
    runtime.admitted(platform='discord', source={}, session_key='synthetic', message_id='1', text='synthetic')
    await recovery_done(runtime)
    assert runtime.consumer.worker and runtime.diagnostics['reload_recovery_started'] == 1
    # The triggering admission is intentionally not replayed before boot/identity
    # verification. A subsequent admission takes the unchanged normal path.
    assert not runtime.admissions


@pytest.mark.asyncio
async def test_no_current_sdk_loop_fails_closed(live):
    runtime, bot, _, _, _ = live
    previous = bot.loop
    bot.loop = None
    try:
        runtime.request_recovery()
        assert runtime.diagnostics['reload_recovery_loop_unavailable'] == 1
        assert runtime.boot_task is None
    finally:
        bot.loop = previous


@pytest.mark.asyncio
async def test_jev_resource_closed_if_boot_fails_before_consumer(runtimes, monkeypatch):
    runtime = runtimes()
    runtime.operations = replace(runtime.operations, jev_enabled=True)
    monkeypatch.setattr(runtime, '_profile_secret', lambda _: 'SYNTHETIC-ONLY')
    import thread_status.integration as integration
    clients = []
    class Client:
        def __init__(self, _):
            self.closed = False
            clients.append(self)
        async def aclose(self):
            self.closed = True
    def fail(*args, **kwargs):
        raise RuntimeError('deliberate_constructor_failure')
    monkeypatch.setattr(integration, 'JevClient', Client)
    monkeypatch.setattr(integration, 'Closure', fail)
    runtime.factory(Native(), None)
    await runtime.boot_task
    assert len(clients) == 1 and clients[0].closed
    assert runtime.store is None and not runtime.listeners


@pytest.mark.asyncio
async def test_unload_cancels_recovered_pending_write(runtimes, monkeypatch):
    from test_consumer_closure import SyntheticDiscord
    from thread_status.closure import Enrollment
    from thread_status.engine import Event
    runtime = runtimes()
    runtime.operations = replace(runtime.operations, title_updates=True,
                                 scopes={'123': Enrollment('123', 'g', 'p', 'task-1', 'task', False)})
    peer = SyntheticDiscord()
    entered = asyncio.Event()
    writes = []
    async def blocked_rename(thread, name):
        entered.set()
        await asyncio.sleep(10)
        writes.append(name)
    peer.rename = blocked_rename
    monkeypatch.setattr(runtime, 'make_peer', lambda: peer)
    synthetic_target(runtime, monkeypatch)
    runtime.request_recovery()
    await recovery_done(runtime)
    generation = runtime.consumer.human_activity('123')
    runtime.consumer.submit(Event('123', 'user_message', '1', generation, 'SYNTHETIC request'))
    async with asyncio.timeout(1):
        await entered.wait()
    runtime.unload()
    await asyncio.sleep(.01)
    await runtime.close_task
    await asyncio.sleep(.01)
    assert not writes and not runtime.listeners and runtime.store is None
    assert runtime.consumer.worker is None


@pytest.mark.asyncio
async def test_unsupported_host_is_safe_noop(runtimes):
    runtime = runtimes()
    runtime.recovery_abi = False  # unsupported seam never prevents ordinary cold SDK boot
    runtime.request_recovery()
    assert runtime.boot_task is None and runtime.consumer is None
    assert runtime.diagnostics['reload_recovery_host_incompatible'] or runtime.diagnostics['reload_recovery_host_unavailable']
    runtime.factory(Native(), None)
    await runtime.boot_task
    assert runtime.consumer.worker
