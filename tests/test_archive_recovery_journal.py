"""Uncertain Discord side effects outlive archive eligibility and retry budgets."""
import asyncio
from dataclasses import replace

import pytest

from thread_status.closure import Closure
from thread_status.jev import Decision
from thread_status.store import Store
from test_consumer_closure import closing, config, facts, receipt


def journal(phase):
    return {'phase': phase, 'config': config().revision, 'generation': 1,
            'message': '10', 'due': 100., 'display': '[done]', 'task': 'task-1',
            'failures': 0, 'watch_until': 1000.}


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['writing', 'recover', 'watch', 'blocked'])
@pytest.mark.parametrize('authority', ['disabled', 'conflict'])
async def test_disabled_journal_survives_reopen_and_recovers(setup, tmp_path, phase, authority):
    store, peer, scope = setup
    store.put('123', journal(phase))
    peer.view = replace(peer.view, archived=True)
    c = Closure(store, peer, {'123': scope}, config(), lambda _: facts(),
                enabled=authority != 'disabled', exclusive_writer=authority != 'conflict')
    for _ in range(5):
        await c.tick()
    assert not peer.patches
    assert store.candidates()['123']['phase'] == 'blocked'
    assert store.results()['123'] == 'archive_disabled_or_writer_conflict'
    store.close()
    reopened = Store(tmp_path / 'state.db')
    try:
        c = Closure(reopened, peer, {'123': scope}, config(), lambda _: replace(facts(), active=1),
                    enabled=True, exclusive_writer=True)
        # Recovery opens the thread; renewed work must not be an eligibility veto.
        await c.tick()
        assert peer.patches == [{'archived': False}]
        assert not peer.view.archived
        assert not reopened.candidates()
        assert reopened.results()['123'] == 'reopened_verified'
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_reenable_without_restart_recovers_writing(setup):
    store, peer, _ = setup
    c = closing(setup)
    store.put('123', journal('writing'))
    peer.view = replace(peer.view, archived=True)
    c.enabled = False
    await c.tick()
    c.enabled = True
    await c.tick()
    assert peer.patches == [{'archived': False}]
    assert store.results()['123'] == 'reopened_verified'
    assert not store.candidates()


@pytest.mark.asyncio
async def test_live_applied_write_readback_failure_recovers_despite_work(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    original_archive, original_get = peer.archive, peer.get_thread
    fail_next = False

    async def archive(thread, archived):
        nonlocal fail_next
        await original_archive(thread, archived)
        fail_next = archived

    async def get(thread):
        nonlocal fail_next
        if fail_next:
            fail_next = False
            raise OSError('synthetic post-write GET unavailable')
        return await original_get(thread)

    peer.archive, peer.get_thread = archive, get
    await c.tick()
    assert peer.view.archived and store.candidates()['123']['phase'] == 'writing'
    c.facts_provider = lambda _: replace(facts(), active=1)
    await c.tick()
    assert peer.patches == [{'archived': True}, {'archived': False}]
    assert not store.candidates()
    assert store.results()['123'] == 'reopened_verified'


@pytest.mark.asyncio
async def test_exhausted_watch_is_bounded_and_restart_can_recover(setup, tmp_path):
    store, peer, scope = setup
    c = closing(setup)
    c.attempts = 2
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    await c.tick()
    assert store.candidates()['123']['phase'] == 'watch'
    peer.pages = [[{'id': '11', 'bot': True}]]
    lookups = 0

    def unavailable(_):
        nonlocal lookups
        lookups += 1
        raise OSError('synthetic ledger unavailable')

    c.facts_provider = unavailable
    for _ in range(10):
        await c.tick()
    assert lookups == 2
    assert peer.view.archived and store.candidates()['123']['phase'] == 'blocked'
    assert store.candidates()['123']['blocked_reason'] == 'retry_exhausted'
    store.close()
    reopened = Store(tmp_path / 'state.db')
    try:
        c = Closure(reopened, peer, {'123': scope}, config(), unavailable,
                    enabled=True, exclusive_writer=True, attempts=2)
        await c.tick()  # Recovery need not wait for closure eligibility to become true.
        assert lookups == 2
        assert not peer.view.archived
        assert reopened.results()['123'] == 'reopened_verified'
        assert not reopened.candidates()
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_recovery_read_failures_are_bounded_even_after_restart(setup):
    store, peer, _ = setup
    store.put('123', journal('blocked'))
    peer.view = replace(peer.view, archived=True)
    c = closing(setup)
    c.attempts = 2
    reads = 0

    async def failed(thread):
        nonlocal reads
        reads += 1
        raise OSError('synthetic recovery GET unavailable')

    original_get = peer.get_thread
    peer.get_thread = failed
    for _ in range(10):
        await c.tick()
    assert reads == 2 and peer.view.archived
    assert store.candidates()['123']['phase'] == 'blocked'
    assert not peer.patches
    peer.get_thread = original_get
    c.invalidate('123', 'fresh_verified_activity')  # Explicit fresh evidence rearms one budget.
    await c.tick()
    assert not peer.view.archived and not store.candidates()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['writing', 'recover', 'watch', 'blocked'])
async def test_new_final_cannot_replace_remote_write_journal(setup, phase):
    store, _, _ = setup
    c = closing(setup)
    store.put('123', journal(phase))
    before = store.candidates()
    assert not await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    assert store.candidates() == before
    assert store.results()['123'] == 'recovery_pending'


@pytest.mark.asyncio
async def test_disabled_during_recovery_get_does_not_write_or_retire(setup):
    store, peer, _ = setup
    c = closing(setup)
    store.put('123', journal('recover'))
    peer.view = replace(peer.view, archived=True)
    original = peer.get_thread

    async def revoked(thread):
        view = await original(thread)
        c.exclusive_writer = False
        return view

    peer.get_thread = revoked
    await c.tick()
    assert not peer.patches and '123' in store.candidates()
    await c.tick()
    assert store.candidates()['123']['phase'] == 'blocked'


@pytest.mark.asyncio
async def test_failed_patch_with_verified_open_get_safely_retires(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    peer.fail_patch = True
    await c.tick()
    assert store.candidates()['123']['phase'] == 'writing'
    await c.tick()
    assert not peer.view.archived and not store.candidates()
    assert store.results()['123'] == 'reopened_verified'


@pytest.mark.asyncio
async def test_failed_concurrent_consider_cannot_delete_applied_archive_journal(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    entered, release = asyncio.Event(), asyncio.Event()
    first = True

    async def work(_):
        nonlocal first
        if first:
            first = False
            entered.set()
            await release.wait()
            raise OSError('synthetic concurrent eligibility failure')
        return facts()

    c.facts_provider = work
    task = asyncio.create_task(c.consider(config().prefixes[-1], Decision('s0', True, True), receipt()))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await c.tick()
        assert peer.view.archived and store.candidates()['123']['phase'] == 'watch'
        before = store.candidates()
        release.set()
        assert not await task
        assert store.candidates() == before
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
