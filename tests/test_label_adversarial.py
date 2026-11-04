"""Adversarial label probes, kept as portable synthetic regressions."""
import asyncio
from dataclasses import replace

import pytest
from thread_status.closure import Closure, Enrollment, Receipt, WorkFacts
from thread_status.config import parse
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from thread_status.store import Store
from thread_status.titles import strip_prefixes
from test_channel_rules import Peer, Judge, raw_rules, row, event
from test_dynamic_enrollment import runtime_at, admit, settle, SOURCE, KEY
from test_tail_titles import Titles
from rename_clock import Clock


@pytest.mark.asyncio
@pytest.mark.parametrize('parent', ['11', '22', '33'])
async def test_get_resolved_parent_isolated_before_and_after_enrollment(tmp_path, parent):
    async with runtime_at(tmp_path, enabled=True, enroll_parents=['11', '22', '33']) as (rt, peer, _):
        rt.reconfigure(parse(raw_rules()))
        peer.view = replace(peer.view, parent=parent, name='Business [42]')
        peer.release.clear()
        judge = Judge()
        rt.consumer.jev = judge
        admit(rt)
        for _ in range(20):
            await asyncio.sleep(0)
        assert not rt.consumer.scopes and not peer.patches and not judge.calls
        assert not rt.consumer.submit(Event('123', 'assistant_message', 'unscoped', 0, 'foreign'))
        peer.release.set()
        await settle(rt)
        assert rt.consumer.scopes['123'].parent == parent
        expected = {'11': '[执行中]', '22': '[B]', '33': '[默认]'}[parent]
        assert peer.view.name == expected + ' Business [42]'
        rt.consumer.submit(event(rt.consumer, '123'))
        await settle(rt)
        assert len(judge.calls) == 1
        config, candidates, state, request = judge.calls[0]
        assert config.revision == rt.config.for_parent(parent).revision
        assert candidates == rt.config.for_parent(parent).route('assistant_message').candidates
        assert 'rename' not in request['questions']
        assert not rt.store.candidates()


@pytest.mark.asyncio
@pytest.mark.parametrize('parent', ['11', '22', '33'])
@pytest.mark.parametrize('command', ['/custom', '/stop'])
async def test_unknown_parent_command_preflight_and_confirmed_stop_do_not_borrow(tmp_path, monkeypatch, parent, command):
    async with runtime_at(tmp_path, enabled=True, enroll_parents=['11', '22', '33']) as (rt, peer, _):
        rt.reconfigure(parse(raw_rules()))
        peer.view = replace(peer.view, parent=parent, name='Business [42]')
        monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '10', 'command': command})
        rt.command(platform='discord', session_key=KEY, command=command[1:], surface='gateway')
        await settle(rt)
        expected = '[B] Business [42]' if parent == '22' and command == '/custom' else 'Business [42]'
        assert peer.view.name == expected
        rt.stopped(platform='discord', session_key=KEY, invalidation_reason='stop_command')
        await settle(rt)
        expected = '[已暂停] Business [42]' if parent == '33' else expected
        assert peer.view.name == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['11', '22', '33'])
async def test_overlapping_displays_are_not_shared_commands_or_closure(tmp_path, target):
    raw = raw_rules()
    raw['channels'][0]['prefixes'] = [row('[shared]', direct=True, command='/a'), row('[onlyA]', close=False)]
    raw['channels'][1]['prefixes'] = [row('[shared]', close=True, command='/b'), row('[onlyB]', direct=True)]
    cfg = parse(raw)
    scopes = {'101': Enrollment('101', '99', target, '101', 'task', False)}
    peer, store, judge = Peer(scopes), Store(tmp_path / 'db'), Judge()
    close = Closure(store, peer, scopes, cfg, lambda s: WorkFacts(s.task, 'ok', 0, 0, 0, False, '999'),
                    enabled=True, exclusive_writer=True, clock=lambda: 1000.)
    engine = Consumer(cfg, peer, judge, store, scopes, closure=close, coalesce=0)
    close.set_generation('101', 0)
    try:
        foreign = cfg.for_parent('22').prefixes[0]
        if target != '22':
            assert not await close.consider(foreign, Decision('s0', True, True), Receipt('101', '101', 'pub', '10', 100., 0, 'final'))
        await engine.start()
        engine.submit(event(engine, '101'))
        await engine.drain()
        assert judge.calls[0][1] == cfg.for_parent(target).route('assistant_message').candidates
        peer.views['101'] = replace(peer.views['101'], name='Business [42]')
        peer.patches.clear()
        engine.stop('101', '/b')
        await engine.drain()
        assert (peer.views['101'].name.startswith('[shared]')) == (target == '22')
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
async def test_a_only_edit_fences_deferred_renames_and_keeps_b(tmp_path):
    cfg = parse(raw_rules())
    scopes = {t: Enrollment(t, '99', p, t, 'task', False) for t, p in [('101', '11'), ('102', '22')]}
    store, peer, clock = Store(tmp_path / 'db'), Peer(scopes), Clock()
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0, clock=clock, sleep=clock.sleep)
    await engine.start()
    try:
        for thread in scopes:
            engine.rename_history[thread].extend([clock(), clock()])
            engine.submit(event(engine, thread, 'user_message', defer_semantic=True))
        await engine.drain()
        assert set(engine.rename_pending) == set(scopes)
        a, b = engine.rename_pending['101'], engine.rename_pending['102']
        raw = raw_rules()
        raw['channels'][0]['prefixes'][0]['description'] += ' edit'
        engine.configure(parse(raw))
        assert not engine._valid(a.event, a.config)
        assert engine._valid(b.event, b.config)
        assert engine.rename_pending['102'] is b
        await clock.advance(601)
        await engine.drain()
        assert peer.patches == [('102', '[B] Business [42]')]
        assert not engine.rename_pending
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mapping', ['unmap', 'move', 'reorder'])
async def test_parent_mapping_and_order_revision_fences(tmp_path, mapping):
    cfg = parse(raw_rules())
    scopes = {t: Enrollment(t, '99', p, t, 'task', False) for t, p in [('101', '11'), ('102', '22'), ('103', '33')]}
    store, peer = Store(tmp_path / 'db'), Peer(scopes)
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0)
    old = {t: engine.thread_config(t) for t in scopes}
    for t in scopes:
        engine.submit(event(engine, t, 'tool_message'))
    raw = raw_rules()
    if mapping == 'unmap':
        raw['channels'][0]['parents'] = ['44']
    elif mapping == 'move':
        raw['channels'][0]['parents'] = ['22']
        raw['channels'][1]['parents'] = ['11', '23']
    else:
        raw['channels'].reverse()
        raw['channels'][0]['parents'].reverse()
    try:
        engine.configure(parse(raw))
        for t in scopes:
            changed = old[t].revision != engine.thread_config(t).revision
            assert engine.generations[t] == int(changed)
            assert (t in engine.pending) == (not changed)
        await engine.start()
        engine.submit(event(engine, '101', 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['101'].name.startswith({'unmap': '[默认]', 'move': '[B]', 'reorder': '[执行中]'}[mapping])
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
async def test_persisted_closure_revisions_across_restart_and_a_edit(tmp_path):
    cfg = parse(raw_rules())
    scopes = {t: Enrollment(t, '99', p, t, 'task', False) for t, p in [('101', '11'), ('102', '22')]}
    peer, store = Peer(scopes), Store(tmp_path / 'db')
    facts = lambda s: WorkFacts(s.task, 'ok', 0, 0, 0, False, '999')
    close = Closure(store, peer, scopes, cfg, facts, enabled=True, exclusive_writer=True, clock=lambda: 101.)
    for t in scopes:
        close.set_generation(t, 0)
        assert await close.consider(cfg.for_scope(scopes[t]).prefixes[-1], Decision('s0', True, True), Receipt(t, t, 'pub', '10', 100., 0, 'final'))
    old = store.candidates()
    store.close()
    store = Store(tmp_path / 'db')
    raw = raw_rules()
    raw['channels'][0]['prefixes'][-1]['description'] += ' edit'
    new = parse(raw)
    close = Closure(store, peer, scopes, new, facts, enabled=True, exclusive_writer=True, clock=lambda: 1000.)
    for t in scopes:
        close.set_generation(t, 0)
    try:
        assert not close._current('101', old['101']) and close._current('102', old['102'])
        await close.tick()
        assert all(r['phase'] == 'needs_revalidation' for r in store.candidates().values())
        assert not any(v.archived for v in peer.views.values())
        assert not await close.consider(cfg.for_parent('11').prefixes[-1], Decision('s0', True, True), Receipt('101', '101', 'pub', '10', 100., 0, 'final'))
        for t in scopes:
            assert await close.consider(new.for_scope(scopes[t]).prefixes[-1], Decision('s0', True, True), Receipt(t, t, 'pub', '11', 900., 0, 'final'))
        close.clock = lambda: 1200.
        await close.tick()
        assert all(v.archived for v in peer.views.values())
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('proposal', ['[B] Business [42] revised', '[长期跟踪] Business [42] revised', 'Business [42] #123 [EP01] [12] revised'])
async def test_generated_title_uses_union_validation_without_foreign_status(tmp_path, proposal):
    cfg = parse(raw_rules())
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    peer, store, titles = Peer(scopes), Store(tmp_path / 'db'), Titles()
    titles.proposal = proposal
    class RenameJudge(Judge):
        async def decide(self, config, candidates, state):
            assert config.revision == cfg.revision
            assert [p.display for p in candidates] == ['[默认]', '[已暂停]']
            assert state['title_requested']
            return Decision('NO_CHANGE', False, False, True)
    engine = Consumer(cfg, peer, RenameJudge(), store, scopes, titles=titles, coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine, '103'))
        await engine.drain()
        if proposal.startswith('['):
            assert not titles.writes and not peer.patches
            assert engine.diagnostics['title_generation_failed'] == 1
        else:
            assert peer.views['103'].name == proposal
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.parametrize('title', ['[EP01] #123 [12] X', '#123 [12] [EP01] X', '[not-owned] X', '[家人] X', '[监控] X', '[已结案] X'])
def test_business_brackets_and_unowned_labels_preserved(title):
    assert strip_prefixes(title, parse(raw_rules()).displays) == title


# Literal inventory cases with placeholder IDs; no production config dependency.
INVENTORY = [
    ('home', '200000000000000001', '200000000000000011', '[长期跟踪] Garden watch'),
    ('chat', '200000000000000002', '200000000000000012', '[长期跟踪] Litter box'),
]


@pytest.mark.asyncio
async def test_real_consumer_inventory_foreign_label_loss(tmp_path):
    raw = raw_rules()
    raw['prefixes'] = [row('[执行中]', direct=True)]
    cfg = parse(raw)
    scopes = {tid: Enrollment(tid, '99', parent, tid, 'task', False) for _, parent, tid, _ in INVENTORY}
    peer, store = Peer(scopes), Store(tmp_path / 'db')
    for _, parent, tid, title in INVENTORY:
        peer.views[tid] = replace(peer.views[tid], name=title)
        assert cfg.for_parent(parent) is cfg
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0)
    await engine.start()
    try:
        assert not store.owned()
        for t in scopes:
            engine.submit(event(engine, t, 'user_message', defer_semantic=True))
        await engine.drain()
        before_after = [(title, peer.views[tid].name) for _, _, tid, title in INVENTORY]
        print('INVENTORY_REAL_CONSUMER', before_after)
        assert all(after == '[执行中] ' + before for before, after in before_after), before_after
    finally:
        await engine.aclose()
        store.close()
