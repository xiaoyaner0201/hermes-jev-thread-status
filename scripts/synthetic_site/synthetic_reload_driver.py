"""Test-only control driver in the isolated gateway; NOT shipped in the wheel.

Calls the real manager, never product factories. Survives the test's force sweeps
as a harness task (not a retained product consumer), exits with the child loop.
"""
import asyncio
import json
from pathlib import Path


def install(ctx):
    def driver(native, adapter):
        async def exercise():
            from hermes_cli.plugins import get_plugin_manager
            manager = get_plugin_manager()
            home = manager.home_path
            request = home / 'synthetic-reload.request'
            target = home / 'synthetic-reload.json'
            while not request.exists():
                await asyncio.sleep(.02)
            events = []
            unsubscribe = manager.on_plugin_loaded(events.append)
            def runtime():
                return next(cb.__self__ for cb in manager._hooks['post_gateway_admission']
                            if cb.__module__.startswith('hermes_plugins.discord_thread_status'))
            old = runtime()
            wired = set(adapter._plugin_handlers_wired)
            rows = []
            try:
                for _ in range(3):
                    await asyncio.to_thread(manager.discover_and_load, True)
                    fresh = runtime()
                    # No manual rewire: pure same-name discovery must recover itself.
                    async with asyncio.timeout(15):
                        while not (fresh.consumer and fresh.consumer.worker and old.store is None
                                   and fresh.recovery_task and fresh.recovery_task.done()):
                            await asyncio.sleep(.02)
                    count = sum(len([cb for cb in callbacks
                                     if cb.__module__.startswith('hermes_plugins.discord_thread_status')])
                                for callbacks in native.extra_events.values())
                    rows.append({'fresh': fresh is not old, 'old_closed': old.closed,
                                 'old_store_closed': old.store is None, 'old_listeners': len(old.listeners),
                                 'fresh_listeners': len(fresh.listeners), 'native_product_listeners': count,
                                 'wired_unchanged': adapter._plugin_handlers_wired == wired,
                                 'diagnostics': dict(fresh.diagnostics)})
                    old = fresh
                target.write_text(json.dumps({'label': 'SYNTHETIC ONLY', 'rows': rows, 'events': events}))
            except Exception as exc:
                target.write_text(json.dumps({'error': type(exc).__name__, 'rows': rows, 'events': events}))
                raise
            finally:
                unsubscribe()
        asyncio.get_running_loop().create_task(exercise(), name='synthetic-reload-driver')
    ctx.register_platform_handler('discord', driver)
