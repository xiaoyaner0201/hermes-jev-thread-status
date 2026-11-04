"""Positive and negative controls for label removal."""
from dataclasses import replace
import sqlite3
import pytest
from test_channel_rules import Peer, Judge, raw_rules, row, event
from test_tail_titles import Titles
from thread_status.closure import Enrollment
from thread_status.config import parse
from thread_status.engine import Consumer
from thread_status.jev import Decision
from thread_status.store import Store

@pytest.mark.asyncio
@pytest.mark.parametrize('channels',[False,True])
async def test_label_free_generated_control_commits(tmp_path,channels):
    raw=raw_rules()
    if not channels: raw.pop('channels')
    cfg=parse(raw);scopes={'103':Enrollment('103','99','33','103','task',False)}
    store,peer,titles=Store(tmp_path/'db'),Peer(scopes),Titles()
    titles.proposal='Business [42] revised'
    class Rename(Judge):
        async def decide(self,config,candidates,state):
            assert state['title_projection_owned']
            return Decision('NO_CHANGE',False,False,True)
    engine=Consumer(cfg,peer,Rename(),store,scopes,titles=titles,coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine,'103'));await engine.drain()
        assert titles.writes==[('sid',titles.proposal)]
        assert peer.patches==[('103',titles.proposal)]
        assert not engine.diagnostics['title_generation_failed']
        print('LABEL FREE POSITIVE',channels,peer.patches)
    finally:
        await engine.aclose();store.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['absent','empty','mapped'])
async def test_existing_zero_owned_legacy_boundary_once(tmp_path,mode):
    path=tmp_path/'production-shaped.db'
    db=sqlite3.connect(path)
    db.execute('PRAGMA user_version=1')
    db.execute('CREATE TABLE owned (prefix TEXT PRIMARY KEY)')
    db.commit();db.close()
    store=Store(path)
    assert store.legacy_owned==()
    raw={'triggers':{'user_message':True},'prefixes':[row('[default]',direct=True)]}
    if mode!='absent': raw['channels']=[] if mode=='empty' else [{'parents':['11']}]
    cfg=parse(raw)
    scopes={'101':Enrollment('101','99','11','101','task',False),'103':Enrollment('103','99','33','103','task',False)}
    peer=Peer(scopes)
    engine=Consumer(cfg,peer,None,store,scopes,coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine,'101','user_message',defer_semantic=True));await engine.drain()
        assert store.thread_owned['101']==('[default]',)
    finally:
        await engine.aclose();store.close()
    store=Store(path)
    try:
        assert store.legacy_owned==()
        assert store.thread_owned=={'101':('[default]',)}
        # New global history cannot become legacy on the next boot.
        store.own('[new-global]',thread='101')
    finally: store.close()
    store=Store(path)
    engine=Consumer(cfg,peer,None,store,scopes,coalesce=0)
    await engine.start()
    try:
        assert store.legacy_owned==()
        peer.views['103']=replace(peer.views['103'],name='[new-global] Foo')
        engine.submit(event(engine,'103','user_message',defer_semantic=True));await engine.drain()
        expected='[default] Foo' if mode=='absent' else '[default] [new-global] Foo'
        print('ZERO LEGACY MIGRATION',mode,peer.views['103'].name)
        assert peer.views['103'].name==expected
    finally:
        await engine.aclose();store.close()
