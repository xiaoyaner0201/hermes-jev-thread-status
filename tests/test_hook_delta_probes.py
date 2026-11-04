"""Independent delta review; actual source and pinned host, synthetic timing only."""
import asyncio
import gc
import threading
import weakref

import pytest
from test_dynamic_enrollment import runtime_at, settle, admit, SOURCE, KEY
from test_host_hook_probes import host_runner, event
import test_host_native
from test_dynamic_native import boot_dynamic
from test_native_context_titles import host_context, tool
from thread_status.command_provenance import observed_quick_aliases, matches_cached_command
native=test_host_native.native

@pytest.mark.asyncio
async def test_sync_stack_proof_and_fresh_event(monkeypatch):
    import hermes_cli.plugins as plugins
    from gateway.run import GatewayRunner
    from hermes_cli.plugins_dispatch import _HOOK_TIMEOUT_BOUNDED_HOOKS
    assert 'pre_command' not in _HOOK_TIMEOUT_BOUNDED_HOOKS
    runner=host_runner(KEY)
    runner.config={'quick_commands':{'fastmodel':{'type':'alias','target':'/model synthetic-model'},'exec':{'type':'exec','target':'ignored'}}}
    live=event('/fastmodel extra'); original_expand=GatewayRunner._hm_expand_alias_quick_command
    changed=[]; ids=[]; snaps=[]; tid=threading.get_ident()
    def expand(e,row):
        changed.append(e)
        return original_expand(e,row)
    monkeypatch.setattr(GatewayRunner,'_hm_expand_alias_quick_command',staticmethod(expand))
    def observe(**kw):
        ids.append(threading.get_ident())
        aliases=observed_quick_aliases(kw['session_key'],kw['command'],kw['alias_used'],kw['args_raw'])
        snaps.append(aliases)
        assert matches_cached_command('/fastmodel extra','/model synthetic-model extra',aliases)
        assert live.text=='/model synthetic-model extra'  # noqa: F821 - callback runs before del live below
    monkeypatch.setattr(plugins,'fire_pre_command_hook',observe)
    await runner._hm_resolve_command(live,live.source,KEY)
    assert ids==[tid]
    assert snaps==[{'fastmodel':{'type':'alias','target':'/model synthetic-model'}}]
    assert len(changed)==2 and changed[0] is live and changed[1] is not live and changed[1].source is None
    assert runner.config['quick_commands']['fastmodel']['target']=='/model synthetic-model'
    # No observer-held frame, runner or event survives the call (host coroutine completed).
    rr,er=weakref.ref(runner),weakref.ref(live)
    del runner,live; changed.clear(); gc.collect()
    assert rr() is None and er() is None
    print('SYNC_PROOF',{'producer_thread':ids[0],'callback_thread':tid,'snapshot':snaps,'live_and_synthetic_expansions':2,'weakrefs_collected':True})

@pytest.mark.asyncio
async def test_real_pluginmanager_callback_thread_and_detached_fail_closed(native):
    manager,rt,_=native
    bot,peer=await boot_dynamic(rt)
    runner=host_runner(KEY); runner.config={'quick_commands':{'fastmodel':{'type':'alias','target':'/model synthetic-model'}}}
    module=__import__(rt.command.__module__.rsplit('.',1)[0]+'.command_provenance',fromlist=['observed_quick_aliases'])
    original=module.observed_quick_aliases; calls=[]; tid=threading.get_ident()
    def observed(*a):
        result=original(*a); calls.append((threading.get_ident(),result)); return result
    try:
        from unittest.mock import patch
        with patch.object(module,'observed_quick_aliases',observed):
            e=event('/fastmodel'); await runner._hm_resolve_command(e,e.source,KEY)
        assert calls==[(tid,{'fastmodel':{'type':'alias','target':'/model synthetic-model'}})]
        assert original(KEY,'model','model','synthetic-model')=={}
        assert await asyncio.to_thread(original,KEY,'model','model','synthetic-model')=={}
        print('MANAGER_THREAD',calls)
    finally:
        await rt.aclose(); await bot.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('same_message',[False,True])
@pytest.mark.parametrize('order',['human_first','context_first'])
async def test_admission_context_interleavings(native,monkeypatch,same_message,order):
    _,rt,_=native; bot,peer=await boot_dynamic(rt)
    entered,release=asyncio.Event(),asyncio.Event(); original=peer.get_message
    async def gated(thread,message):
        if (order=='human_first' and message=='11') or (order=='context_first' and message=='10'):
            entered.set(); await release.wait()
        return await original(thread,message)
    monkeypatch.setattr(peer,'get_message',gated)
    try:
        if order=='human_first':
            admit(rt,message='11',text='New real request')
            await asyncio.wait_for(entered.wait(),2)
            with host_context(key=KEY,message='11' if same_message else '10'):
                tool(identity='joining-output')
                await asyncio.sleep(0)
        else:
            with host_context(key=KEY,message='10'):
                tool(identity='old-output')
                await asyncio.wait_for(entered.wait(),2)
            admit(rt,message='10' if same_message else '11',text='New real request')
            for _ in range(20): await asyncio.sleep(0)
        release.set(); await settle(rt)
        assert rt.consumer.request['123']['text']=='New real request'
        assert rt.diagnostics['native_tool_message']==int(order=='human_first' and same_message)
        assert not rt.jobs and not rt.admitting and not rt.admission_tokens and not rt.consumer.enrollment_pins
        if not same_message: assert ('sid','turn') not in rt.turns
        print('ORDER',order,same_message,dict(rt.diagnostics))
    finally:
        release.set(); await rt.aclose(); await bot.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('first',['human','context','control'])
async def test_aclose_midflight_cleans_ownership(native,monkeypatch,first):
    _,rt,_=native; bot,peer=await boot_dynamic(rt)
    entered=asyncio.Event(); release=asyncio.Event()
    async def block(*a): entered.set(); await release.wait(); return {'bot':False,'author_id':'42'}
    monkeypatch.setattr(peer,'get_message',block)
    try:
        if first=='human': admit(rt)
        elif first=='context':
            with host_context(key=KEY): tool()
        else:
            monkeypatch.setattr(rt,'_command_source',lambda key:{**SOURCE,'message_id':'10','command':'/stop'})
            rt.command(platform='discord',session_key=KEY,command='stop',surface='gateway')
        await asyncio.wait_for(entered.wait(),2)
        await asyncio.wait_for(rt.aclose(),2)
        assert not rt.jobs and not rt.admitting and not rt.admission_tokens and not rt.consumer.enrollment_pins
        assert not rt.turns and not rt.pending_bindings
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and t.get_name().startswith('discord-thread-status')]
    finally:
        release.set(); await rt.aclose(); await bot.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('same_message',[False,True])
async def test_two_contexts_join_without_stale_binding(native,monkeypatch,same_message):
    _,rt,_=native; bot,peer=await boot_dynamic(rt)
    entered,release=asyncio.Event(),asyncio.Event(); original=peer.get_message
    async def block(*a): entered.set(); await release.wait(); return await original(*a)
    monkeypatch.setattr(peer,'get_message',block)
    try:
        with host_context(key=KEY,message='10'):
            tool(identity='first'); await asyncio.wait_for(entered.wait(),2)
        with host_context(sid='sid' if same_message else 'other',key=KEY,message='10' if same_message else '11'):
            tool(sid='sid' if same_message else 'other',identity='second'); await asyncio.sleep(0)
        release.set(); await settle(rt)
        assert rt.diagnostics['cold_human_admission']==1
        assert rt.diagnostics['native_tool_message']==(2 if same_message else 1)
        assert ('other','turn') not in rt.turns
        assert not rt.jobs and not rt.admitting and not rt.admission_tokens and not rt.pending_bindings
    finally:
        release.set(); await rt.aclose(); await bot.close()

@pytest.mark.asyncio
async def test_provenance_error_does_not_lose_existing_scope_invalidation(tmp_path,monkeypatch):
    import thread_status.command_provenance as provenance
    async with runtime_at(tmp_path) as (rt,peer,_):
        admit(rt); await settle(rt)
        before=rt.consumer.generations['123']; patches=list(peer.patches)
        # Simulate an unavailable frame API, one of the introspection error paths.
        def unavailable(*a): raise RuntimeError('synthetic frame API unavailable')
        error=None
        with monkeypatch.context() as m:
            m.setattr(provenance.sys,'_getframe',unavailable)
            try:
                rt.command(platform='discord',session_key=KEY,command='stop',alias_used='stop',surface='gateway')
            except Exception as exc:
                error=repr(exc)
        await settle(rt)
        print('PROVENANCE_ERROR',{'callback_error':error,'before_generation':before,'after_generation':rt.consumer.generations['123'],'stopped':'123' in rt.consumer.stopped,'patches_unchanged':patches==peer.patches})
        assert error is None,'optional alias provenance must fail closed without escaping callback'
        assert rt.consumer.generations['123']>before and '123' in rt.consumer.stopped
