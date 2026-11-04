"""Label removal gates; only synthetic peers, real Consumer and host hooks."""
import asyncio
from dataclasses import replace
import pytest
import test_context_normalization
from test_channel_rules import Peer, Judge, raw_rules, row, event
from test_normalize import section
from test_tail_titles import Titles
from thread_status.closure import Enrollment
from thread_status.config import parse
from thread_status.engine import Consumer
from thread_status.integration import Runtime
from thread_status.jev import Decision
from thread_status.operations import parse_operations
from thread_status.store import Store

context_rig = test_context_normalization.rig

@pytest.mark.asyncio
@pytest.mark.parametrize('proposal', ['[长期跟踪] Business [42] revised',
    'Business [42] [长期跟踪] revised', '[retired] Business [42] revised',
    'Business [42] [retired] revised'])
async def test_generated_global_label_rejected_without_identifier_confound(tmp_path, proposal):
    cfg=parse(raw_rules())
    scopes={'103':Enrollment('103','99','33','103','task',False)}
    peer,store,titles=Peer(scopes),Store(tmp_path/'db'),Titles()
    store.own('[retired]',thread='other')
    titles.proposal=proposal
    class Rename(Judge):
        async def decide(self,config,candidates,state):
            assert state['title_projection_owned']
            return Decision('NO_CHANGE',False,False,True)
    engine=Consumer(cfg,peer,Rename(),store,scopes,titles=titles,coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine,'103')); await engine.drain()
        print('GENERATION',repr(proposal),'native',titles.writes,'PATCH',peer.patches,'diagnostics',dict(engine.diagnostics))
        assert not titles.writes and not peer.patches
        assert engine.diagnostics['title_generation_failed']==1
    finally:
        await engine.aclose();store.close()

def collision_config():
    return parse({'triggers':{'user_message':True},
        'prefixes':[row('[X]'),row('[run]',direct=True)],
        'channels':[{'parents':['888'],'prefixes':[row('[X]foreign')]}]})

@pytest.mark.asyncio
async def test_foreign_longer_display_not_partially_removed_consumer(tmp_path):
    scopes={'103':Enrollment('103','99','33','103','task',False)}
    cfg=collision_config();store=Store(tmp_path/'db');peer=Peer(scopes)
    peer.views['103']=replace(peer.views['103'],name='[X]foreign Business [42]')
    engine=Consumer(cfg,peer,None,store,scopes,coalesce=0)
    await engine.start()
    try:
        assert engine.retained_display(peer.views['103'].name,cfg)==''
        engine.submit(event(engine,'103','user_message',defer_semantic=True));await engine.drain()
        print('COLLISION PATCH',peer.patches)
        assert peer.views['103'].name=='[run] [X]foreign Business [42]'
    finally:
        await engine.aclose();store.close()

@pytest.mark.asyncio
async def test_foreign_longer_display_not_partially_removed_context(context_rig):
    rt=context_rig.runtime;rt.config=collision_config()
    e=context_rig.event('[X]foreign Business [42]');before=e.source.chat_name
    await rt.pre_gateway_dispatch(event=e)
    print('COLLISION CONTEXT',repr(before),'->',repr(e.source.chat_name))
    assert e.source.chat_name==before

@pytest.mark.parametrize('form',['chat','responses','anthropic'])
def test_foreign_longer_display_not_partially_removed_metadata(tmp_path,form):
    rt=Runtime(collision_config(),parse_operations({'enabled':True,'normalize_metadata':True,
        'enrollments':[{'thread_id':'103','parent_id':'33','guild_id':'99','task_id':'103','kind':'task'}]}),tmp_path/'data')
    rt.metadata_paths['103']='Guild / #parent / '
    before=section('Guild / #parent / [X]foreign Business [42]','103')
    request=({'instructions':before} if form=='responses' else {'system':[{'type':'text','text':before}]} if form=='anthropic' else {'messages':[{'role':'system','content':before}]})
    result=rt.middleware(request=request,platform='discord')
    print('COLLISION METADATA',form,result)
    assert result is None

@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['429','timeout_applied','exception_applied','foreign_echo','manual_equal','verified'])
async def test_record_ownership_only_on_verified_patch_get(tmp_path,monkeypatch,outcome):
    import thread_status.engine as engine_module
    monkeypatch.setattr(engine_module,'RENAME_WRITE_TIMEOUT',.025)
    scopes={'101':Enrollment('101','99','11','101','task',False)}
    store=Store(tmp_path/'db');peer=Peer(scopes)
    original=peer.rename
    async def rename(thread,name):
        if outcome=='429':
            error=RuntimeError('synthetic 429');error.retry_after=1;raise error
        if outcome in ('timeout_applied','exception_applied'):
            await original(thread,name)
            if outcome=='timeout_applied': await asyncio.sleep(1)
            raise RuntimeError('uncertain applied')
        if outcome=='foreign_echo':
            await original(thread,name)
            peer.views[thread]=replace(peer.views[thread],name='foreign human name')
        else: await original(thread,name)
    peer.rename=rename
    if outcome=='manual_equal': peer.views['101']=replace(peer.views['101'],name='[执行中] Business [42]')
    engine=Consumer(parse(raw_rules()),peer,None,store,scopes,coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine,'101','user_message',defer_semantic=True));await engine.drain()
        print('OWNERSHIP',outcome,dict(store.thread_owned),store.owned())
        assert dict(store.thread_owned)==({'101':('[执行中]',)} if outcome=='verified' else {})
    finally:
        await engine.aclose();store.close()

@pytest.mark.asyncio
async def test_eviction_of_current_label_reopens_stacking_observation(tmp_path):
    raw=raw_rules();raw['channels'][0]['prefixes']=[row('[X]',direct=True)]
    scopes={'101':Enrollment('101','99','11','101','task',False)}
    scopes.update({str(1000+i):Enrollment(str(1000+i),'99','33',str(1000+i),'task',False) for i in range(1024)})
    store=Store(tmp_path/'db');peer=Peer(scopes)
    engine=Consumer(parse(raw),peer,None,store,scopes,coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine,'101','user_message',defer_semantic=True));await engine.drain()
        assert store.thread_owned['101']==('[X]',)
        threads=list(scopes)[1:]
        for i in range(0,len(threads),32):
            for thread in threads[i:i+32]: engine.submit(event(engine,thread,'user_message',defer_semantic=True))
            await engine.drain()
        assert len(peer.patches)==1025 and '101' not in store.thread_owned
        raw['channels'][0]['parents']=['44'];raw['channels'][1]['parents']=['11']
        engine.configure(parse(raw))
        engine.submit(event(engine,'101','user_message',defer_semantic=True));await engine.drain()
        print('EVICTION CURRENT LABEL',peer.views['101'].name,'thread rows',len(store.thread_owned),'patch count',len(peer.patches))
        assert peer.views['101'].name=='[B] [X] Business [42]'
        assert '[X]' in store.owned()
    finally:
        await engine.aclose();store.close()

@pytest.mark.asyncio
async def test_live_snapshot_refresh_after_boot_no_sqlite_in_hooks(context_rig,tmp_path):
    rig=context_rig;rt=rig.runtime
    raw=raw_rules();raw['channels'][0]['parents']=['789'];raw['channels'][0]['prefixes']=[row('[X]',direct=True)]
    cfg=parse(raw);rt.config=cfg
    rt.operations=replace(rt.operations,normalize_metadata=True)
    store=Store(tmp_path/'db');peer=Peer(rt.scopes)
    rt.store=store;rt.data_dir.mkdir()
    engine=Consumer(cfg,peer,None,store,rt.scopes,coalesce=0,on_update=rt._save_report)
    rt.consumer=engine;rt._save_report();old=rt.thread_owned_prefixes
    await engine.start()
    try:
        engine.submit(event(engine,'123','user_message',defer_semantic=True));await engine.drain()
        assert '123' not in old and rt.thread_owned_prefixes['123']==('[X]',)
        raw['channels'][0]['parents']=['888'];rt.reconfigure(parse(raw))
        calls=[];store.db.set_trace_callback(calls.append)
        e=rig.event('[X] Business [42]');before=e.source.chat_name
        await rt.pre_gateway_dispatch(event=e)
        assert e.source.chat_name.endswith(' / Business [42]')
        result=rt.middleware(request={'instructions':section(before)},platform='discord')
        assert result['request']['instructions']==section(e.source.chat_name)
        assert not calls
        print('LIVE SNAPSHOT published after write; hook+middleware SQL statements',calls)
    finally:
        store.db.set_trace_callback(None);await engine.aclose();store.close()
