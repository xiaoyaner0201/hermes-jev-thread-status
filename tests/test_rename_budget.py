"""Foreground-only rename-budget regression tests; no provider or Discord sockets."""
import asyncio
from dataclasses import replace

import pytest
import pytest_asyncio

from thread_status.config import parse
from thread_status.engine import Consumer, Event
from test_consumer_closure import SyntheticJev
from rename_clock import Clock, settle


def vocabulary():
    return parse({'triggers': {'user_message': True, 'assistant_message': True}, 'prefixes': [
        {'display': '[已暂停]', 'description': 'paused', 'triggers': {'command_list': ['/stop']}},
        {'display': '[执行中]', 'description': 'running', 'triggers': {'user_message': 'direct'}},
        {'display': '[需反馈]', 'description': 'feedback', 'triggers': {'assistant_message': 'jev'}},
    ]})


@pytest_asyncio.fixture
async def rig(setup):
    store, peer, scope = setup
    clock = Clock()
    engine = Consumer(vocabulary(), peer, SyntheticJev(), store, {'123': scope}, coalesce=0)
    # Attribute injection also lets the functional assertions run on the exact BASE.
    engine.clock, engine.sleep = clock, clock.sleep
    await engine.start()
    yield engine, peer, clock
    await engine.aclose()


async def user(engine, identity='u', thread='123'):
    generation = engine.new_work(thread)
    engine.submit(Event(thread, 'user_message', identity, generation, 'request'))
    await engine.drain()


async def final(engine, identity='f', thread='123'):
    engine.submit(Event(thread, 'assistant_message', identity, engine.generations[thread],
                        'response', phase='final'))
    await engine.drain()


async def spend(engine):
    await user(engine)
    await final(engine)


@pytest.mark.asyncio
async def test_budget_latest_wins_and_single_deferred_patch(rig):
    engine, peer, clock = rig
    await spend(engine)
    assert len(peer.patches) == 2
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(peer.patches) == 2
    await user(engine, 'new')
    await final(engine, 'new-final')
    assert len(peer.patches) == 2
    assert engine.rename_report()['pending_count'] == 1
    assert engine.rename_report()['threads']['123']['due'] == 1600
    assert len(engine.rename_jobs) == 1
    await clock.advance(599)
    assert len(peer.patches) == 2
    # Latest feedback already equals the remote name: no unnecessary PATCH.
    engine.stop('123', '/stop')
    await engine.drain()
    await clock.advance(1)
    assert peer.patches[-1] == {'name': '[已暂停] Business [42]'}
    assert len(peer.patches) == 3
    assert engine.rename_report()['pending_count'] == 0
    assert engine.diagnostics['rename_coalesced'] >= 2


@pytest.mark.asyncio
async def test_stop_is_written_at_window_reopen(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(peer.patches) == 2
    await clock.advance(600)
    assert peer.view.name == '[已暂停] Business [42]'
    assert len(peer.patches) == 3


@pytest.mark.asyncio
async def test_new_generation_replaces_deferred_stop(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    await user(engine, 'new')
    assert len(peer.patches) == 2
    await clock.advance(600)
    assert peer.view.name == '[执行中] Business [42]'
    assert len(peer.patches) == 3
    assert not any('[已暂停]' in patch['name'] for patch in peer.patches)


@pytest.mark.asyncio
async def test_equal_latest_projection_does_not_patch(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    await user(engine, 'new')
    await final(engine, 'new-final')
    await clock.advance(600)
    assert len(peer.patches) == 2
    assert engine.rename_report()['pending_count'] == 0


class RateLimited(Exception):
    retry_after = 250


@pytest.mark.asyncio
@pytest.mark.parametrize('error,delay', [(TimeoutError(), 120), (OSError('failed'), 120),
                                       (RateLimited(), 250)])
async def test_failure_backoff_no_immediate_triple_retry(rig, error, delay):
    engine, peer, clock = rig
    rename = peer.rename
    calls = []

    async def flaky(thread, name):
        calls.append(clock())
        if len(calls) == 1:
            raise error
        await rename(thread, name)

    peer.rename = flaky
    await user(engine)
    assert calls == [1000]
    assert engine.diagnostics['rename_backoff'] == 1
    engine.stop('123', '/stop')
    await engine.drain()
    assert calls == [1000]
    await clock.advance(delay - 1)
    assert calls == [1000]
    await clock.advance(1)
    assert calls == [1000, 1000 + delay]
    assert peer.view.name == '[已暂停] Business [42]'
    assert engine.rename_report()['pending_count'] == 0


@pytest.mark.asyncio
async def test_permanent_failure_is_bounded_even_with_new_events(rig):
    engine, peer, clock = rig
    calls = []

    async def failing(thread, name):
        calls.append(clock())
        raise OSError('permanent')

    original = peer.rename
    peer.rename = failing
    await user(engine)
    assert calls == [1000]
    await clock.advance(120)
    assert calls == [1000, 1120]
    await clock.advance(480)  # Two uncertain dispatches occupy the local window.
    assert calls == [1000, 1120, 1600]
    await user(engine, 'new')
    await clock.advance(599)
    assert len(calls) == 3
    assert engine.diagnostics['rename_failed'] == 1
    report = engine.rename_report()
    assert report['pending_count'] == 1
    assert report['threads']['123']['blocked'] is True
    assert report['threads']['123']['due'] == 2200
    assert len(engine.rename_jobs) == 1
    # Three attempts per initial episode, then one probe per finite cooldown.
    await clock.advance(1)
    assert calls == [1000, 1120, 1600, 2200]
    assert engine.rename_report()['threads']['123']['due'] == 3400
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(calls) == 4  # New events cannot bypass the circuit.
    peer.rename = original
    await clock.advance(1200)
    assert peer.view.name == '[已暂停] Business [42]'
    assert engine.rename_report()['pending_count'] == 0
    assert engine.diagnostics['rename_probe'] == 2
    assert engine.diagnostics['rename_circuit_closed'] == 1


@pytest.mark.asyncio
async def test_deferred_business_title_coalesces_with_latest_status(rig):
    engine, peer, clock = rig
    await spend(engine)
    event = Event('123', 'assistant_message', 'business', engine.generations['123'], 'response')
    expected = peer.view.name
    await engine._rename(event, engine.config, engine.config.prefixes[-1], 'New business [42]', expected)
    await engine._rename(event, engine.config, engine.config.prefixes[-1], 'Latest business [42]', expected)
    engine._set_status(event, engine.config.prefixes[1])
    await engine._rename(event, engine.config, engine.config.prefixes[1])
    assert len(peer.patches) == 2
    await clock.advance(600)
    assert peer.view.name == '[执行中] Latest business [42]'
    assert len(peer.patches) == 3


@pytest.mark.asyncio
async def test_deferred_business_projection_preserves_human_rename(rig):
    engine, peer, clock = rig
    await spend(engine)
    event = Event('123', 'assistant_message', 'business', engine.generations['123'], 'response')
    await engine._rename(event, engine.config, engine.config.prefixes[-1], 'New business [42]', peer.view.name)
    assert len(peer.patches) == 2
    peer.view = replace(peer.view, name='Human business [42]')
    await clock.advance(600)
    assert peer.view.name == 'Human business [42]'
    assert len(peer.patches) == 2
    assert engine.diagnostics['projection_manual_rename'] == 1


@pytest.mark.asyncio
async def test_deferred_status_preserves_human_business(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(peer.patches) == 2
    peer.view = replace(peer.view, name='Human business [42]')
    await clock.advance(600)
    assert peer.view.name == '[已暂停] Human business [42]'


@pytest.mark.asyncio
async def test_drain_and_close_do_not_wait_for_deferred_write(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await asyncio.wait_for(engine.drain(), .5)
    assert len(peer.patches) == 2
    assert engine.rename_report()['pending_count'] == 1
    await asyncio.wait_for(engine.aclose(), .5)
    assert not engine.rename_jobs
    assert engine.rename_report()['pending_count'] == 0
    await clock.advance(600)
    assert len(peer.patches) == 2


@pytest.mark.asyncio
async def test_other_thread_has_independent_budget(rig):
    engine, peer, clock = rig
    original_get, original_rename = peer.get_thread, peer.rename
    other = replace(peer.view, thread='456')
    other_patches = []

    async def get(thread):
        return other if thread == '456' else await original_get(thread)

    async def rename(thread, name):
        nonlocal other
        if thread == '456':
            other_patches.append(name)
            other = replace(other, name=name)
        else:
            await original_rename(thread, name)

    engine.scopes['456'] = replace(engine.scopes['123'], thread='456')
    engine.generations['456'] = 0
    engine.write_locks['456'] = asyncio.Lock()
    peer.get_thread, peer.rename = get, rename
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(peer.patches) == 2
    await user(engine, thread='456')
    assert other_patches == ['[执行中] Business [42]']
    await final(engine, thread='456')
    assert other_patches[-1] == '[需反馈] Business [42]'
    assert len(other_patches) == 2
    assert engine.rename_report()['pending_count'] == 1
    await clock.advance(600)
    assert len(peer.patches) == 3


@pytest.mark.asyncio
async def test_trailing_window_is_not_a_fixed_bucket(rig):
    engine, peer, clock = rig
    await user(engine)
    await clock.advance(100)
    await final(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    await clock.advance(500)
    assert peer.view.name.startswith('[已暂停]')
    assert len(peer.patches) == 3
    await user(engine, 'next')
    assert len(peer.patches) == 3
    assert engine.rename_report()['threads']['123']['due'] == 1700
    await clock.advance(99)
    assert len(peer.patches) == 3
    await clock.advance(1)
    assert peer.view.name.startswith('[执行中]')
    assert len(peer.patches) == 4


@pytest.mark.asyncio
async def test_actual_sdk_style_sleep_is_cancelled_then_deferred(rig, monkeypatch):
    import thread_status.engine as module
    monkeypatch.setattr(module, 'RENAME_WRITE_TIMEOUT', .01)
    engine, peer, clock = rig
    rename = peer.rename
    calls, cancelled = [], asyncio.Event()

    async def sleeping(thread, name):
        calls.append(clock())
        if len(calls) == 1:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        await rename(thread, name)

    peer.rename = sleeping
    await user(engine)
    assert cancelled.is_set()
    assert calls == [1000] and not peer.patches
    await clock.advance(119)
    assert calls == [1000]
    await clock.advance(1)
    assert calls == [1000, 1120]
    assert len(peer.patches) == 1


@pytest.mark.asyncio
async def test_generation_invalidated_during_deferred_get_never_patches_stale_status(rig):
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
    assert entered.is_set()
    generation = engine.new_work('123')
    engine.submit(Event('123', 'user_message', 'latest', generation, 'new request'))
    await settle()
    release.set()
    await engine.drain()
    await settle()
    assert len(peer.patches) == 3
    assert peer.view.name.startswith('[执行中]')
    assert not any('[已暂停]' in patch['name'] for patch in peer.patches)


@pytest.mark.asyncio
@pytest.mark.parametrize('blocker', ['archived', 'permission', 'scope', 'generation', 'config'])
async def test_deferred_rechecks_authority_and_validity(rig, blocker):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    if blocker == 'archived':
        peer.view = replace(peer.view, archived=True)
    elif blocker == 'permission':
        peer.view = replace(peer.view, manage_threads=False)
    elif blocker == 'scope':
        peer.view = replace(peer.view, parent='outside')
    elif blocker == 'generation':
        engine.invalidate('123', 'reset')
    else:
        engine.configure(parse({}))
    await clock.advance(600)
    assert len(peer.patches) == 2
    assert engine.rename_report()['pending_count'] == 0


@pytest.mark.asyncio
async def test_native_commit_does_not_wait_for_discord_budget(rig):
    from test_tail_titles import Judge, Titles, vocabulary as title_vocabulary
    engine, peer, clock = rig
    engine.configure(title_vocabulary())
    engine.titles = Titles()
    engine.jev = Judge()
    await spend(engine)
    engine.submit(Event('123', 'assistant_message', 'new-business', engine.generations['123'],
                        'a new topic', session_id='sid', turn_id='new', phase='final'))
    await engine.drain()
    assert len(peer.patches) == 2
    assert engine.titles.title == 'Business [42] new topic'
    assert len(engine.titles.writes) == len(engine.titles.calls) == 1
    assert engine.rename_report()['pending_count'] == 1
    await clock.advance(600)
    assert peer.view.name == '[done] Business [42] new topic'
    assert len(peer.patches) == 3
    assert len(engine.titles.writes) == len(engine.titles.calls) == 1


@pytest.mark.asyncio
async def test_successful_patch_with_failed_readback_still_spends_budget(rig):
    engine, peer, clock = rig
    rename, get = peer.rename, peer.get_thread
    fail_readback = False

    async def write(thread, name):
        nonlocal fail_readback
        await rename(thread, name)
        fail_readback = True

    async def read(thread):
        nonlocal fail_readback
        if fail_readback:
            fail_readback = False
            raise OSError('lost readback')
        return await get(thread)

    peer.rename, peer.get_thread = write, read
    await user(engine)
    assert len(peer.patches) == 1
    await clock.advance(120)  # GET observes equality; no duplicate PATCH.
    assert len(peer.patches) == 1
    assert engine.rename_failures['123'] == 0
    peer.rename = rename
    await final(engine)
    assert len(peer.patches) == 2
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(peer.patches) == 2
    assert engine.rename_report()['threads']['123']['due'] == 1600


@pytest.mark.asyncio
async def test_exponential_backoff_caps_at_window_but_honours_long_retry_after(rig):
    engine, peer, clock = rig
    engine.attempts = 6
    calls = []

    async def fail(thread):
        calls.append(clock())
        if len(calls) == 5:
            error = RateLimited()
            error.retry_after = 900
            raise error
        raise OSError('failed')

    # Fail before dispatch to isolate backoff from uncertain-PATCH accounting.
    peer.get_thread = fail
    await user(engine)
    for delay in (120, 240, 480, 600, 900):
        await clock.advance(delay - 1)
        count = len(calls)
        await clock.advance(1)
        assert len(calls) == count + 1
    assert engine.diagnostics['rename_attempts_exhausted'] == 1
    assert len(calls) == 6


@pytest.mark.asyncio
async def test_no_change_assessment_keeps_latest_approved_deferred_status(rig):
    from thread_status.jev import Decision
    engine, peer, clock = rig
    await user(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    assert len(peer.patches) == 2
    await user(engine, 'new')
    await final(engine, 'select-feedback')

    async def no_change(config, candidates, state):
        return Decision('NO_CHANGE', False, False)

    engine.jev.decide = no_change
    await final(engine, 'keep-feedback')
    assert len(peer.patches) == 2
    await clock.advance(600)
    assert peer.view.name == '[需反馈] Business [42]'
    assert len(peer.patches) == 3


@pytest.mark.asyncio
async def test_close_cancels_active_deferred_get_without_patch(rig):
    engine, peer, clock = rig
    await spend(engine)
    engine.stop('123', '/stop')
    await engine.drain()
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def read(thread):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    peer.get_thread = read
    await clock.advance(600)
    assert entered.is_set()
    await asyncio.wait_for(engine.aclose(), .5)
    assert cancelled.is_set() and not engine.rename_jobs
    await clock.advance(600)
    assert len(peer.patches) == 2
