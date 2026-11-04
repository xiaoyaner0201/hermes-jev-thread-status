"""Observed read cancellation/worker progress, not just timeout introspection."""
import asyncio
from dataclasses import replace

import pytest

from thread_status.config import parse
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from test_tail_titles import Titles


class Judge:
    def __init__(self):
        self.states = []
        self.closed = False

    async def decide(self, config, candidates, state):
        self.states.append(state)
        return Decision('NO_CHANGE', False, False, True)

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize('read_number', [1, 2])
@pytest.mark.parametrize('unload_while_blocked', [False, True])
async def test_discord_read_settles_and_other_target_progresses(setup, monkeypatch, read_number,
                                                               unload_while_blocked):
    import thread_status.tail as tail
    monkeypatch.setattr(tail, 'DISCORD_READ_TIMEOUT', .03)
    store, peer, scope = setup
    config = parse({'auto_title': True, 'triggers': {'assistant_message': True}})
    judge, titles = Judge(), Titles()
    original_get = peer.get_thread
    entered, settled = asyncio.Event(), asyncio.Event()
    calls = 0
    active = 0

    async def read(thread):
        nonlocal calls, active
        if thread == '999':
            return replace(peer.view, thread='999')
        calls += 1
        if calls == read_number:
            active += 1
            entered.set()
            try:
                await asyncio.Event().wait()  # Never externally released.
            finally:
                active -= 1
                settled.set()
        return await original_get(thread)

    peer.get_thread = read
    e = Consumer(config, peer, judge, store,
                 {'123': scope, '999': replace(scope, thread='999')},
                 titles=titles, coalesce=0, title_updates=False)
    await e.start()
    worker = e.worker
    try:
        gen = e.new_work('123')
        assert e.submit(Event('123', 'assistant_message', 'blocked', gen, 'new topic', session_id='sid'))
        await asyncio.wait_for(entered.wait(), 1)
        if unload_while_blocked:
            await asyncio.wait_for(e.aclose(), 1)
        else:
            gen2 = e.new_work('999')
            assert e.submit(Event('999', 'assistant_message', 'other', gen2, 'other target', session_id='sid'))
            await asyncio.wait_for(e.drain(), 1)
            assert e.diagnostics['title_read_timeout'] == 1
            assert any(s['visible_evidence']['text'] == 'other target' for s in judge.states)
            assert len(titles.writes) == 1  # Only the unblocked target may commit.
            assert not peer.patches
        assert settled.is_set() and active == 0
    finally:
        await asyncio.wait_for(e.aclose(), 1)
    assert worker.done() and e.worker is None and judge.closed


@pytest.mark.asyncio
async def test_positive_reads_still_project_title(setup):
    store, peer, scope = setup
    config = parse({'auto_title': True, 'triggers': {'assistant_message': True}})
    titles, judge = Titles(), Judge()
    e = Consumer(config, peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(Event('123', 'assistant_message', 'positive', gen, 'topic', session_id='sid'))
        await asyncio.wait_for(e.drain(), 1)
        assert peer.view.name == titles.proposal
        assert len(titles.writes) == 1
        assert not e.diagnostics['title_read_timeout']
    finally:
        await e.aclose()
