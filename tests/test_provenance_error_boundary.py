"""Optional host-internal provenance cannot bypass command invalidation."""
import asyncio
import builtins
import gc
import importlib
import threading
import weakref
from types import SimpleNamespace

import pytest

from test_dynamic_enrollment import KEY, SOURCE, admit, runtime_at, settle
from test_host_hook_probes import event, host_runner
from thread_status.command_provenance import matches_cached_command, observed_quick_aliases


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['frame', 'accessor', 'event', 'import', 'callback'])
async def test_capture_errors_keep_invalidation_and_loop_owned_diagnostic(tmp_path, monkeypatch, fault):
    import hermes_cli.plugins as plugins
    import thread_status.command_provenance as provenance
    from gateway.run import GatewayRunner

    async with runtime_at(tmp_path) as (rt, peer, _):
        admit(rt)
        await settle(rt)
        before = rt.consumer.generations['123']
        patches = list(peer.patches)
        loop_thread = threading.get_ident()
        updates = []
        original_command = rt._command

        def command_on_loop(*args):
            updates.append(threading.get_ident())
            original_command(*args)

        def unavailable(*args, **kwargs):
            raise RuntimeError('synthetic optional provenance failure')

        monkeypatch.setattr(rt, '_command', command_on_loop)
        runner, live = host_runner(KEY), event()
        runner_ref, event_ref = weakref.ref(runner), weakref.ref(live)
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', rt.command)
        with monkeypatch.context() as m:
            if fault == 'frame':
                m.setattr(provenance, 'sys', SimpleNamespace(_getframe=unavailable))
            elif fault == 'accessor':
                m.setattr(GatewayRunner, '_hm_quick_commands', unavailable)
            elif fault == 'event':
                # Host reads args before the callback; only provenance's read fails.
                original_args = live.get_command_args
                calls = []

                def args():
                    calls.append(True)
                    return original_args() if len(calls) == 1 else unavailable()

                m.setattr(live, 'get_command_args', args)
            elif fault == 'import':
                original_import = builtins.__import__

                def importing(name, *args, **kwargs):
                    if name == 'gateway.run':
                        raise ImportError('synthetic incompatible host import')
                    return original_import(name, *args, **kwargs)

                m.setattr(builtins, '__import__', importing)
            else:
                m.setattr(provenance, 'observed_quick_aliases', unavailable)
            if fault in ('frame', 'import', 'callback'):
                await asyncio.to_thread(rt.command, platform='discord', session_key=KEY,
                                        command='stop', alias_used='stop', surface='gateway')
            else:
                await runner._hm_command_hooks(live, live.source, KEY, 'stop', 'stop')
        await settle(rt)
        assert updates == [loop_thread]
        assert rt.diagnostics['quick_alias_provenance_error'] == 1
        assert rt.consumer.generations['123'] > before
        assert '123' in rt.consumer.stopped
        assert peer.patches == patches
        if fault == 'event':
            # The injected bound method belongs to this test, not the observer.
            del original_args, args
        del runner, live
        gc.collect()
        assert runner_ref() is None and event_ref() is None


@pytest.mark.parametrize('fault', ['import', 'parse', 'resolve', 'expand', 'missing_expand'])
def test_alias_matching_host_errors_fail_closed(monkeypatch, fault):
    from gateway.platforms.event import MessageEvent
    from gateway.run import GatewayRunner
    import hermes_cli.commands as commands

    def unavailable(*args, **kwargs):
        raise RuntimeError('synthetic incompatible helper')

    if fault == 'import':
        original_import = builtins.__import__

        def importing(name, *args, **kwargs):
            if name == 'gateway.platforms.event':
                raise ImportError('synthetic incompatible host import')
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, '__import__', importing)
    elif fault == 'parse':
        monkeypatch.setattr(MessageEvent, 'get_command', unavailable)
    elif fault == 'resolve':
        monkeypatch.setattr(commands, 'resolve_command', unavailable)
    else:
        monkeypatch.setattr(GatewayRunner, '_hm_expand_alias_quick_command',
                            None if fault == 'missing_expand' else unavailable)
    aliases = {'fastmodel': {'type': 'alias', 'target': '/model synthetic-model'}}
    assert matches_cached_command('/fastmodel', '/model synthetic-model', aliases) is False
    assert matches_cached_command('/model cached-args', '/model observed-args', aliases) is True


@pytest.mark.asyncio
async def test_matching_error_rejects_control_without_leaking_ownership(tmp_path, monkeypatch):
    from gateway.run import GatewayRunner

    async with runtime_at(tmp_path) as (rt, peer, _):
        monkeypatch.setattr(rt, '_command_source', lambda key: {
            **SOURCE, 'message_id': '10', 'command': '/fastmodel'})
        monkeypatch.setattr(GatewayRunner, '_hm_expand_alias_quick_command', None)
        rt._enroll_control(KEY, '/model synthetic-model', None, quick_aliases={
            'fastmodel': {'type': 'alias', 'target': '/model synthetic-model'}})
        await settle(rt)
        assert rt.diagnostics['enroll_rejected_unverified'] == 1
        assert not rt.scopes and not peer.patches
        assert not rt.jobs and not rt.admission_tokens and not rt.consumer.enrollment_pins


@pytest.mark.parametrize('error', [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_base_exceptions_are_not_swallowed(monkeypatch, error):
    from gateway.run import GatewayRunner
    from thread_status.integration import Runtime

    def interrupted(*args, **kwargs):
        raise error()

    monkeypatch.setattr(importlib.import_module('thread_status.command_provenance'),
                        'observed_quick_aliases', interrupted)
    with pytest.raises(error):
        Runtime.command(SimpleNamespace(), platform='discord', command='stop', surface='gateway')
    monkeypatch.setattr(GatewayRunner, '_hm_expand_alias_quick_command', interrupted)
    with pytest.raises(error):
        matches_cached_command('/fastmodel', '/model synthetic-model', {
            'fastmodel': {'type': 'alias', 'target': '/model synthetic-model'}})


def test_detached_missing_producer_has_no_alias_authority(monkeypatch):
    from gateway.run import GatewayRunner

    producer_type = next(cls for cls in GatewayRunner.__mro__ if '_hm_command_hooks' in cls.__dict__)
    monkeypatch.delattr(producer_type, '_hm_command_hooks')
    assert observed_quick_aliases(KEY, 'model', 'model', 'synthetic-model') == {}
