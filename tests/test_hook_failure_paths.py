"""Fail-closed compatibility probes through the actual PluginManager/host producer."""

from types import SimpleNamespace
import pytest
import test_host_native
from test_dynamic_native import boot_dynamic
from test_dynamic_enrollment import KEY, admit, settle
from test_host_hook_probes import host_runner,event
native=test_host_native.native

@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['frame_api','missing_producer_code','accessor'])
async def test_real_host_dispatch_continues_and_observer_invalidation_is_preserved(native,monkeypatch,fault):
    manager,rt,_=native; bot,peer=await boot_dynamic(rt)
    import importlib
    module=importlib.import_module(rt.command.__module__.rsplit('.',1)[0]+'.command_provenance')
    from gateway.run import GatewayRunner
    import tools.async_delegation as delegation
    monkeypatch.setattr(delegation,'interrupt_for_session',lambda **kw:0)
    try:
        admit(rt); await settle(rt)
        before=rt.consumer.generations['123']; patches=list(peer.patches)
        runner=host_runner(KEY); e=event()
        # Retain the exact pinned producer to exercise that actual code after an
        # incompatible internal API lookup is injected. No host/source file edits.
        producer=runner._hm_command_hooks
        failures=[]
        original_report=manager._report_hook_failure
        def report(name,cb,kw,exc,**more):
            failures.append((name,type(exc).__name__,str(exc)))
            return original_report(name,cb,kw,exc,**more)
        monkeypatch.setattr(manager,'_report_hook_failure',report)
        def unavailable(*a): raise RuntimeError('synthetic provenance API unavailable')
        with monkeypatch.context() as m:
            if fault=='frame_api': m.setattr(module,'sys',SimpleNamespace(_getframe=unavailable))
            elif fault=='missing_producer_code': m.setattr(GatewayRunner,'_hm_command_hooks',None)
            else: m.setattr(GatewayRunner,'_hm_quick_commands',unavailable)
            result=await producer(e,e.source,KEY,'stop','stop')
            reply=await runner._handle_stop_command(e)
        await settle(rt)
        after=rt.consumer.generations['123']
        print('HOST_ERROR_PATH',{'fault':fault,'observer_failures':failures,'producer_result':result,'reply':reply,'before':before,'after':after,'stopped':'123' in rt.consumer.stopped,'patches_unchanged':patches==peer.patches})
        assert 'No active task to stop.' in reply
        assert not failures
        if fault in ('frame_api','accessor'):
            assert rt.diagnostics['quick_alias_provenance_error'] == 1
        else:
            # A missing producer code object gracefully returns {} without raising.
            assert rt.diagnostics['quick_alias_provenance_error'] == 0
        # Desired contract: lack of alias authority is not lack of invalidation.
        assert after>before and '123' in rt.consumer.stopped
    finally:
        await rt.aclose(); await bot.close()

@pytest.mark.asyncio
async def test_incompatible_host_detached_callback_returns_empty_authority_not_exception(native,monkeypatch):
    _,rt,_=native
    from gateway.run import GatewayRunner
    import importlib
    module=importlib.import_module(rt.command.__module__.rsplit('.',1)[0]+'.command_provenance')
    monkeypatch.setattr(GatewayRunner,'_hm_command_hooks',None)
    # A detached call has no authority regardless of whether the old producer API exists.
    assert module.observed_quick_aliases(KEY,'model','model','synthetic-model')=={}
