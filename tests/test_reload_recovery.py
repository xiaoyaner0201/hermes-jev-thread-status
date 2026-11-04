"""Real manager + unchanged host wiring regression; synthetic SDK, no login."""
import asyncio
from types import SimpleNamespace
import weakref

import pytest

from test_host_native import native
from test_current_reload_gateway import CURRENT

pytestmark = pytest.mark.skipif(not CURRENT, reason='current frozen reload host only')


def current_runtime(manager):
    return next(cb.__self__ for cb in manager._hooks['post_gateway_admission']
                if cb.__module__.startswith('hermes_plugins.discord_thread_status'))


@pytest.mark.parametrize('rapid', [False, True])
@pytest.mark.asyncio
async def test_same_name_force_reload_recovers_without_loaded_event(native, monkeypatch, rapid):
    manager, old, home = native
    import discord
    from discord.ext import commands
    from gateway.config import Platform
    from gateway.platforms.base import BasePlatformAdapter
    from gateway.run import GatewayRunner
    import gateway.run as run

    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    await bot._async_setup_hook()
    bot._ready.set()  # Synthetic ready SDK, no login/connect.
    runner = object.__new__(GatewayRunner)
    adapter = SimpleNamespace(platform=Platform.DISCORD, _client=bot, gateway_runner=runner,
                              _owner_profile=None, _plugin_handler_native=None,
                              _plugin_handlers_wired=None, name='Discord')
    runner.adapters = {Platform.DISCORD: adapter}
    runner._profile_adapters = {}
    runner._primary_profile_name = 'default'
    runner._gateway_loop = bot.loop
    runner.config = SimpleNamespace(multiplex_profiles=False)
    monkeypatch.setattr(run, '_gateway_runner_ref', weakref.ref(runner))
    monkeypatch.setattr(run, '_hermes_home', home)
    events = []
    unsubscribe = manager.on_plugin_loaded(events.append)
    runtimes = [old]
    try:
        BasePlatformAdapter._wire_plugin_handlers(adapter, bot)
        await old.boot_task
        assert old.consumer and old.consumer.worker
        wired = set(adapter._plugin_handlers_wired)
        for step in range(3):
            if rapid:
                manager.discover_and_load(force=True)  # no loop turn between successive unload/registers
            else:
                await asyncio.to_thread(manager.discover_and_load, True)
            fresh = current_runtime(manager)
            runtimes.append(fresh)
            BasePlatformAdapter._wire_plugin_handlers(adapter, bot)
            if rapid and step < 2:
                continue
            for _ in range(100):
                if fresh.consumer and fresh.consumer.worker:
                    break
                await asyncio.sleep(.01)
            assert fresh is not old
            assert fresh.consumer and fresh.consumer.worker, dict(fresh.diagnostics)
            assert old.closed and old.store is None and not old.listeners
            assert adapter._plugin_handlers_wired == wired
            assert sum(len(v) for v in bot.extra_events.values()) == 5
            old = fresh
        assert events == [], 'pure same-name reload must not rely on new-plugin notification'
        assert all(r.closed and r.store is None and not r.listeners for r in runtimes[:-1])
    finally:
        unsubscribe()
        manager.unload()
        await asyncio.sleep(.01)
        for runtime in runtimes:
            if runtime.close_task:
                await runtime.close_task
        await bot.close()
    assert all(not r.listeners and r.store is None for r in runtimes)
