"""Fake-peer rename scheduling probes against the exact read-only implementation."""
import asyncio
from dataclasses import replace
import json

import pytest
import pytest_asyncio

from thread_status.config import parse
from thread_status.engine import Consumer, Event
from test_consumer_closure import SyntheticDiscord, SyntheticJev
from test_rename_budget import vocabulary, user, final, spend
from rename_clock import Clock, settle
from thread_status.store import Store
from thread_status.closure import Enrollment


@pytest_asyncio.fixture
async def rig(tmp_path):
    clock, peer = Clock(), SyntheticDiscord()
    store = Store(tmp_path / 'state.db')
    engine = Consumer(vocabulary(), peer, SyntheticJev(), store,
                      {'123': Enrollment('123', 'g', 'p', 'task-1', 'task', False)},
                      clock=clock, sleep=clock.sleep, coalesce=0)
    await engine.start()
    try:
        yield engine, peer, clock
    finally:
        await engine.aclose()
        store.close()


def trace(label, **state):
    print(label, json.dumps(state, ensure_ascii=False, default=str), flush=True)


@pytest.mark.asyncio
async def test_gateway_deferred_predicate_can_accept_a_permanently_blocked_stop(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    calls = []
    async def fail(thread, name):
        calls.append(clock())
        raise OSError('temporary outage')
    original = peer.rename
    peer.rename = fail
    for delay in (600, 120, 480):
        await clock.advance(delay)
    peer.rename = original  # Healthy again before another canonical stop.
    engine.stop('123', '/stop')
    await engine.drain()
    report = engine.rename_report()
    diagnostics = dict(engine.diagnostics)
    accepted_by_gateway_test = (peer.view.name.startswith('[已暂停]')
        or (report['pending_count'] == 1
            and diagnostics.get('rename_budget_exhausted', 0) >= 1
            and diagnostics.get('status_selected_command', 0) >= 1))
    assert accepted_by_gateway_test and report['threads']['123']['blocked']
    assert report['threads']['123']['due'] == 2800 and engine.rename_jobs
    await clock.advance(10000)
    assert peer.view.name == '[已暂停] Business [42]'
    assert len(calls) == 3
    trace('gateway_predicate_false_positive', accepted=accepted_by_gateway_test,
          report=report, diagnostics=diagnostics, remote=peer.view.name, calls=calls)


@pytest.mark.asyncio
async def test_transient_sdk_429_exhaustion_must_recover_after_shared_window(rig, monkeypatch):
    import thread_status.engine as module
    monkeypatch.setattr(module, 'RENAME_WRITE_TIMEOUT', .01)
    engine, peer, clock = rig
    original = peer.rename
    calls, cancelled = [], []
    # Other clients remain throttled until t=2200; our uncertain dispatches
    # now also reserve slots, so the third timeout cannot occur before t=1600.
    async def sdk_style(thread, name):
        calls.append(clock())
        if clock() < 2200:
            try:
                await asyncio.Event().wait()  # discord.py internally sleeping on 429
            finally:
                cancelled.append(clock())
        else:
            await original(thread, name)
    peer.rename = sdk_style
    await user(engine)
    for delay in (120, 480):
        await clock.advance(delay)
        await asyncio.sleep(.03)
        await settle()
    trace('three_sdk_timeouts', calls=calls, cancelled=cancelled, report=engine.rename_report())
    assert calls == [1000, 1120, 1600]
    await clock.advance(240)  # New stop must remain pending inside the circuit.
    engine.stop('123', '/stop')
    await engine.drain()
    assert engine.rename_report()['threads']['123']['blocked']
    assert calls == [1000, 1120, 1600]
    await clock.advance(10000)
    trace('healthy_stop_still_blocked', calls=calls, patches=peer.patches,
          report=engine.rename_report(), current_status=engine.current_status,
          jobs=len(engine.rename_jobs))
    assert peer.view.name == '[已暂停] Business [42]'


@pytest.mark.asyncio
@pytest.mark.parametrize('defer_first', [False, True])
async def test_status_during_business_readback_does_not_misclassify_own_patch_as_manual(rig, defer_first):
    from test_tail_titles import Titles, Judge
    engine, peer, clock = rig
    cfg = parse({'auto_title': True, 'triggers': {'tool_message': True, 'assistant_message': True}, 'prefixes': [
        {'display': '[已暂停]', 'description': 'paused', 'triggers': {'command_list': ['/stop']}},
        {'display': '[执行中]', 'description': 'running', 'triggers': {'tool_message': 'direct'}},
        {'display': '[需反馈]', 'description': 'feedback', 'triggers': {'assistant_message': 'jev'}},
    ]})
    engine.configure(cfg)
    engine.titles, engine.jev = Titles(), Judge()
    engine.titles.proposal = 'Approved business [42]'
    gen = engine.new_work('123')
    approval = Event('123', 'assistant_message', 'approved-business', gen, 'approved',
                     session_id='sid', turn_id='approved-turn', phase='final')
    if defer_first:
        engine.submit(Event('123', 'tool_message', 'seed-direct', gen, 'stage', defer_semantic=True))
        await engine.drain()
        await final(engine, 'seed-final')
        assert len(peer.patches) == 2
        engine.submit(approval)
        await engine.drain()
        assert engine.rename_pending['123'].base == 'Approved business [42]'
    original_get = peer.get_thread
    entered, release = asyncio.Event(), asyncio.Event()
    reads = 0
    async def gated_get(thread):
        nonlocal reads
        reads += 1
        if reads == (2 if defer_first else 4):
            entered.set()
            await release.wait()
        return await original_get(thread)
    peer.get_thread = gated_get
    try:
        if defer_first:
            await clock.advance(600)
        else:
            engine.submit(approval)
        await asyncio.wait_for(entered.wait(), .5)
        assert engine.titles.title == 'Approved business [42]'
        assert len(engine.titles.writes) == 1
        # A real direct-status submit, same generation, while the tail's PATCH is awaiting readback.
        engine.submit(Event('123', 'tool_message', 'new-direct', gen, 'new stage'))
        await settle()
        trace('coalesced_while_readback_active', remote=peer.view.name,
              pending_base=engine.rename_pending['123'].base,
              pending_expected=engine.rename_pending['123'].expected,
              current_status=engine.current_status)
        release.set()
        await engine.drain()
        await clock.advance(600)
        trace('own_patch_misclassified_manual', defer_first=defer_first, remote=peer.view.name, patches=peer.patches,
              diagnostics=dict(engine.diagnostics), report=engine.rename_report())
        assert peer.view.name == '[执行中] Approved business [42]'
    finally:
        release.set()
        await engine.drain()


@pytest.mark.asyncio
async def test_uncertain_applied_timeout_exposes_response_only_budget(rig, monkeypatch):
    import thread_status.engine as module
    monkeypatch.setattr(module, 'RENAME_WRITE_TIMEOUT', .01)
    engine, peer, clock = rig
    original = peer.rename
    applied = []
    async def apply_then_lose_response(thread, name):
        await original(thread, name)
        applied.append(clock())
        if len(applied) == 1:
            await asyncio.Event().wait()
    peer.rename = apply_then_lose_response
    await user(engine)
    await clock.advance(120)  # Equality clears failure, not the dispatch debit.
    await final(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    trace('uncertain_timeout_accounting', applied=applied, counted=list(engine.rename_history['123']),
          patches=peer.patches, report=engine.rename_report())
    assert applied == [1000, 1120]
    assert list(engine.rename_history['123']) == [1000, 1120]
    assert engine.rename_report()['threads']['123']['due'] == 1600
    await clock.advance(480)
    assert applied == [1000, 1120, 1600]
    assert peer.view.name == '[已暂停] Business [42]'


@pytest.mark.asyncio
async def test_drain_waits_for_active_deferred_flush(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    original_get = peer.get_thread
    entered, release = asyncio.Event(), asyncio.Event()
    async def get(thread):
        entered.set()
        await release.wait()
        return await original_get(thread)
    peer.get_thread = get
    await clock.advance(600)
    assert entered.is_set() and engine.rename_active == {'123'}
    draining = asyncio.create_task(engine.drain())
    try:
        await settle()
        assert not draining.done()
        release.set()
        await asyncio.wait_for(draining, .5)
        assert peer.view.name == '[已暂停] Business [42]'
        trace('drain_active_flush_pass', patches=peer.patches, report=engine.rename_report())
    finally:
        release.set()
        await asyncio.gather(draining, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('invalidation', ['stop', 'new_work', 'human_activity', 'config'])
async def test_status_only_cannot_inherit_invalid_business_proposal(rig, invalidation):
    engine, peer, clock = rig
    await spend(engine)
    event = Event('123', 'assistant_message', 'business', engine.generations['123'], 'approved')
    await engine._rename(event, engine.config, engine.config.prefixes[-1],
                         'Invalidated proposal [42]', peer.view.name)
    if invalidation == 'stop':
        engine.stop('123', '/stop')
    elif invalidation == 'new_work':
        await user(engine, 'new')
    elif invalidation == 'human_activity':
        engine.human_activity('123')
    else:
        engine.configure(parse({}))
    await engine.drain()
    await clock.advance(600)
    assert 'Invalidated proposal' not in peer.view.name
    assert not any('Invalidated proposal' in p['name'] for p in peer.patches)
    trace('invalid_business_not_inherited', invalidation=invalidation, remote=peer.view.name,
          report=engine.rename_report())


@pytest.mark.asyncio
async def test_direct_status_keeps_same_generation_deferred_business(rig):
    engine, peer, clock = rig
    cfg = parse({'triggers': {'tool_message': True, 'assistant_message': True}, 'prefixes': [
        {'display': '[已暂停]', 'description': 'paused', 'triggers': {'command_list': ['/stop']}},
        {'display': '[执行中]', 'description': 'run', 'triggers': {'tool_message': 'direct'}},
        {'display': '[需反馈]', 'description': 'feedback', 'triggers': {'assistant_message': 'jev'}},
    ]})
    engine.configure(cfg)
    gen = engine.new_work('123')
    # Seed a legitimately spent local budget through actual writes.
    stage = Event('123', 'tool_message', 'start', gen, 'stage', defer_semantic=True)
    engine.submit(stage)
    await engine.drain()
    await final(engine)
    assert len(peer.patches) == 2
    event = Event('123', 'assistant_message', 'business', gen, 'approved')
    await engine._rename(event, cfg, cfg.prefixes[-1], 'Approved business [42]', peer.view.name)
    engine.submit(replace(stage, id='later-stage'))
    await engine.drain()
    await clock.advance(600)
    assert peer.view.name == '[执行中] Approved business [42]'
    trace('direct_coalescing_pass', patches=peer.patches)
