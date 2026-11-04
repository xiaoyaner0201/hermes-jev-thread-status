"""Regression boundaries for persisted uncertain writes, disabled titles and bounded ownership."""
import asyncio
from dataclasses import replace
import pytest
from thread_status.store import Store
from thread_status.closure import Closure
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from test_consumer_closure import closing, config, receipt, facts, SyntheticDiscord, SyntheticJev


def test_bad_state_schema_releases_writer_lease(tmp_path):
    import sqlite3
    path = tmp_path / 'state.db'
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA user_version=999')
    for _ in range(2):
        with pytest.raises(ValueError, match='unsupported_state_version'):
            Store(path)


def test_state_refuses_duplicate_process_writer(tmp_path):
    a = Store(tmp_path / 'state.db')
    try:
        with pytest.raises(ValueError, match='state_writer_conflict'):
            Store(tmp_path / 'state.db')
    finally:
        a.close()
    b = Store(tmp_path / 'state.db')
    b.close()


@pytest.mark.asyncio
async def test_disabled_title_still_cancels_closure(setup):
    store, peer, scope = setup
    c = closing(setup)
    e = Consumer(config(user=False), peer, SyntheticJev(), store, {'123': scope}, closure=c, coalesce=0)
    e.generations['123'] = 1
    await e.start()
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    e.human_activity('123')
    await c.tick()
    assert not peer.patches and not store.candidates()
    await e.aclose()


@pytest.mark.asyncio
async def test_unknown_bot_work_blocks_archive(setup):
    store, peer, _ = setup
    c = closing(setup, work=lambda _: replace(facts(), observed_through='10'))
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    peer.pages = [[{'id': '11', 'bot': True}]]
    await c.tick()
    assert not peer.patches


@pytest.mark.asyncio
async def test_no_write_after_handover_revoked(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    c.exclusive_writer = False
    await c.tick()
    assert not peer.patches and store.results()['123'] == 'archive_disabled_or_writer_conflict'


@pytest.mark.asyncio
async def test_durable_uncertain_write_reopens_on_restart(tmp_path):
    from thread_status.closure import Enrollment
    path = tmp_path / 'state.db'
    a = Store(path)
    scopes = {'123': Enrollment('123', 'g', 'p', 'task-1', 'task', False)}
    peer = SyntheticDiscord()
    c = Closure(a, peer, scopes, config(), lambda _: facts(), enabled=True, exclusive_writer=True, clock=lambda: 101)
    c.set_generation('123', 1)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    # Simulate crash after Discord commits PATCH, before independent GET.
    row = a.candidates()['123']
    row['phase'] = 'writing'
    a.put('123', row)
    peer.view = replace(peer.view, archived=True)
    a.close()
    b = Store(path)
    try:
        recovered = Closure(b, peer, scopes, config(), lambda _: facts(), enabled=True, exclusive_writer=True)
        await recovered.tick()
        assert peer.patches == [{'archived': False}]
        assert b.results()['123'] == 'reopened_verified'
    finally:
        b.close()


@pytest.mark.asyncio
async def test_pagination_budget_fail_closed(setup):
    store, peer, _ = setup
    c = closing(setup)
    c.max_pages = 1
    peer.pages = [[{'id': str(i), 'bot': True} for i in range(11, 111)]]
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    for _ in range(5):
        await c.tick()
    assert not peer.patches and store.results()['123'] == 'archive_failed'


@pytest.mark.asyncio
async def test_new_activity_during_final_fetch_never_resurrects_candidate(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    original = peer.get_thread
    calls = 0
    async def fetched(thread):
        nonlocal calls
        calls += 1
        if calls == 3:  # tick: eligibility, last eligibility, final exact-thread fetch
            c.invalidate('123', 'human_activity')
        return await original(thread)
    peer.get_thread = fetched
    await c.tick()
    assert not peer.patches and not store.candidates()


@pytest.mark.asyncio
async def test_shutdown_cancels_inflight_jev(setup):
    store, peer, scope = setup
    jev = SyntheticJev()
    jev.release.clear()
    e = Consumer(config(), peer, jev, store, {'123': scope}, coalesce=0)
    await e.start()
    gen = e.new_work('123')
    e.submit(Event('123', 'tool_message', 'blocked', gen, 'synthetic'))
    await jev.entered.wait()
    await e.aclose()
    assert e.worker is None and not peer.patches
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                and t.get_name() == 'discord-thread-status-consumer']
