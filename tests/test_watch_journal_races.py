"""F1: stale history/facts completions cannot erase post-write recovery intent."""
import asyncio

import pytest

from thread_status.closure import Closure
from thread_status.jev import Decision
from thread_status.store import Store
from test_consumer_closure import closing, config, facts, receipt


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['watch', 'writing'])
@pytest.mark.parametrize('awaited', ['history', 'facts'])
@pytest.mark.parametrize('change', ['human', 'disabled', 'writer_revoked'])
async def test_post_write_await_preserves_latest_journal(setup, tmp_path, phase, awaited, change):
    store, peer, scope = setup
    clock = [101.]
    c = closing(setup, now=lambda: clock[0])
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    original_page = peer.page
    entered, release = asyncio.Event(), asyncio.Event()

    async def page(thread, after):
        # For the writing branch hold only the post-PATCH scan.
        if phase == 'watch' or peer.view.archived:
            if awaited == 'history':
                entered.set()
                await release.wait()
                return []
            return [{'id': '11', 'bot': True}]
        return await original_page(thread, after)

    async def work(_):
        if (phase == 'watch' or peer.view.archived) and awaited == 'facts':
            entered.set()
            await release.wait()
        return facts()

    if phase == 'watch':
        await c.tick()
        clock[0] = store.candidates()['123']['watch_until'] + 1
    peer.page, c.facts_provider = page, work
    task = asyncio.create_task(c.tick())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert peer.view.archived
        if change == 'human':
            c.invalidate('123', 'human_activity')
        elif change == 'disabled':
            c.enabled = False
        else:
            c.exclusive_writer = False
        latest = store.candidates()
        patches = list(peer.patches)
        release.set()
        await task
        assert store.candidates() == latest
        assert peer.patches == patches
        # Both live activity and authority loss retain a durable recovery path.
        if change == 'human':
            await c.tick()
            assert not peer.view.archived and not store.candidates()
        else:
            await c.tick()
            assert store.candidates()['123']['phase'] == 'blocked'
            assert peer.patches == patches
            store.close()
            reopened = Store(tmp_path / 'state.db')
            try:
                restored = Closure(reopened, peer, {'123': scope}, config(), lambda _: facts(),
                                   enabled=True, exclusive_writer=True)
                await restored.tick()
                assert not peer.view.archived and not reopened.candidates()
                assert reopened.results()['123'] == 'reopened_verified'
            finally:
                reopened.close()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_ordinary_empty_watch_expiry_retires(setup):
    store, peer, _ = setup
    clock = [101.]
    c = closing(setup, now=lambda: clock[0])
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    await c.tick()
    clock[0] = store.candidates()['123']['watch_until'] + 1
    await c.tick()
    assert peer.view.archived and not store.candidates()
    assert peer.patches == [{'archived': True}]
    assert store.results()['123'] == 'archived_verified'


@pytest.mark.asyncio
@pytest.mark.parametrize('read', [1, 2])
async def test_recovery_read_cannot_retire_or_write_over_newer_row(setup, read):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    await c.tick()
    c.invalidate('123', 'first_activity')
    original = peer.get_thread
    count = 0
    latest = None

    async def get(thread):
        nonlocal count, latest
        view = await original(thread)
        count += 1
        if count == read:
            c.invalidate('123', 'second_activity')
            latest = store.candidates()
        return view

    peer.get_thread = get
    await c.tick()
    assert store.candidates() == latest
    assert peer.patches == ([{'archived': True}] if read == 1 else
                            [{'archived': True}, {'archived': False}])
    assert store.candidates()['123']['recovery_reason'] == 'second_activity'
    peer.get_thread = original
    await c.tick()
    assert not peer.view.archived and not store.candidates()
