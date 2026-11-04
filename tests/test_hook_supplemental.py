import asyncio
from types import SimpleNamespace
import pytest
import test_host_native
from test_dynamic_enrollment import KEY, SOURCE, admit, settle
from test_dynamic_native import boot_dynamic
from test_native_context_titles import host_context, tool, pre
from test_host_hook_probes import host_runner,event
from thread_status.config import parse
native=test_host_native.native

@pytest.mark.asyncio
async def test_provenance_error_must_not_allow_late_real_tool_patch(native,monkeypatch):
    manager,rt,_=native; bot,peer=await boot_dynamic(rt)
    import importlib
    module=importlib.import_module(rt.command.__module__.rsplit('.',1)[0]+'.command_provenance')
    cfg=parse({'triggers':{'tool_message':True},'prefixes':[{'display':'[late]','description':'tool output','triggers':{'tool_message':'direct'}}]})
    rt.config=rt.consumer.config=rt.consumer.closure.config=cfg
    import tools.async_delegation as delegation
    monkeypatch.setattr(delegation,'interrupt_for_session',lambda **kw:0)
    try:
        admit(rt); await settle(rt)
        with host_context(key=KEY):
            pre(); await asyncio.sleep(0)
            assert ('sid','turn') in rt.turns
            runner=host_runner(KEY); e=event()
            def unavailable(*a): raise RuntimeError('synthetic provenance API unavailable')
            with monkeypatch.context() as m:
                m.setattr(module,'sys',SimpleNamespace(_getframe=unavailable))
                await runner._hm_command_hooks(e,e.source,KEY,'stop','stop')
                reply=await runner._handle_stop_command(e)
            tool(identity='late-after-command'); await settle(rt)
        print('LATE_REAL_TOOL',{'host_reply':reply,'native_tool_accepted':rt.diagnostics['native_tool_message'],'patches':peer.patches,'generation':rt.consumer.generations['123']})
        assert not peer.patches,'command invalidation must reject old-turn tool authority despite alias-inspection failure'
    finally:
        await rt.aclose(); await bot.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['identity_exception','identity_bot','eligibility_exception','queue_full'])
async def test_failed_bootstrap_releases_maps(native,monkeypatch,failure):
    _,rt,_=native; bot,peer=await boot_dynamic(rt)
    try:
        if failure=='identity_bot':
            peer.bot=True
        elif failure in ('identity_exception','eligibility_exception'):
            async def broken(*a): raise LookupError('synthetic unavailable')
            monkeypatch.setattr(peer,'get_message' if failure=='identity_exception' else 'get_thread',broken)
        else:
            # Only pressure the ownership queue; synthetic blockers are owned tasks.
            gate=asyncio.Event()
            tasks=[asyncio.create_task(gate.wait()) for _ in range(128)]
            rt.jobs.update(tasks)
        with host_context(key=KEY): tool()
        await asyncio.sleep(0)
        if failure=='queue_full':
            assert not rt.admitting and not rt.admission_tokens
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True); rt.jobs.clear()
        await settle(rt)
        assert not rt.consumer.scopes and not peer.patches and not rt.turns and not rt.pending_bindings
        assert not rt.admitting and not rt.admission_tokens and not rt.jobs and not rt.consumer.enrollment_pins
    finally:
        await rt.aclose(); await bot.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('order',['control_first','context_first'])
async def test_precommand_control_context_order(native,monkeypatch,order):
    _,rt,_=native; bot,peer=await boot_dynamic(rt)
    entered,release=asyncio.Event(),asyncio.Event(); original=peer.get_message
    async def block(thread,message):
        if message==('11' if order=='control_first' else '10'):
            entered.set(); await release.wait()
        return await original(thread,message)
    monkeypatch.setattr(peer,'get_message',block)
    monkeypatch.setattr(rt,'_command_source',lambda key:{**SOURCE,'message_id':'11','command':'/stop'})
    def stop(): rt.command(platform='discord',session_key=KEY,command='stop',surface='gateway')
    try:
        if order=='control_first':
            stop(); await asyncio.wait_for(entered.wait(),2)
            with host_context(key=KEY,message='10'): tool()
        else:
            with host_context(key=KEY,message='10'):
                tool(); await asyncio.wait_for(entered.wait(),2)
            stop()
        for _ in range(25): await asyncio.sleep(0)
        release.set(); await settle(rt)
        assert '123' in rt.consumer.scopes and '123' in rt.consumer.stopped
        assert not rt.turns and not peer.patches and not rt.consumer.current_status
        assert not rt.jobs and not rt.admitting and not rt.admission_tokens and not rt.consumer.enrollment_pins
    finally:
        release.set(); await rt.aclose(); await bot.close()
