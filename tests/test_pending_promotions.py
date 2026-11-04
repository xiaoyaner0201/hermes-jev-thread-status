"""Exact final receipts join the target tail without repeating semantics/generation."""
import asyncio
from dataclasses import replace
import time

import pytest

from thread_status.closure import Closure
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from thread_status.publisher import Publisher
from test_consumer_closure import config, facts, SyntheticJev
from test_tail_titles import Titles


@pytest.mark.asyncio
@pytest.mark.parametrize('timing', ['startup', 'judgment', 'generation', 'published'])
@pytest.mark.parametrize('supersede', ['', 'evidence', 'config', 'generation'])
async def test_exact_promotion_waits_for_its_revision(setup, timing, supersede):
    store, peer, scope = setup
    cfg = replace(config(delay=120), auto_title=True)
    titles = Titles()

    class Judge(SyntheticJev):
        async def decide(self, *args):
            await super().decide(*args)
            return Decision('s0', True, True, True)

    judge = Judge()
    blocked = judge if timing == 'judgment' else titles if timing == 'generation' else None
    if blocked:
        blocked.release.clear()
    closure = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                      enabled=True, exclusive_writer=True)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, closure=closure, titles=titles, coalesce=0)
    publisher = Publisher(e, peer, 'synthetic', 'bot')
    original = peer.get_message

    async def observed(thread, message):
        return {**await original(thread, message), 'delivered_at': time.time()}

    peer.get_message = observed
    gen = e.new_work('123')
    args = dict(thread='123', task='task-1', message='10', generation=gen,
                body='synthetic final', session_id='sid', turn_id='turn')
    try:
        assert await publisher.delivered(**args, phase='stage')
        if timing != 'startup':
            await e.start()
            if blocked:
                await asyncio.wait_for(blocked.entered.wait(), 1)
            else:
                await e.drain()
        assert await publisher.delivered(**args, phase='final')
        assert not await publisher.delivered(**args, phase='final')
        if timing == 'startup':
            await e.start()
        for _ in range(20):
            await asyncio.sleep(.001)
        if blocked:
            assert len(e.promotions) == 1 and not store.candidates()
            assert not e.diagnostics['receipt_semantics_stale']
        if supersede == 'evidence':
            e.submit(Event('123', 'assistant_message', 'new', gen, 'new evidence'))
        elif supersede == 'config':
            e.configure(replace(cfg, revision='new-config'))
        elif supersede == 'generation':
            e.new_work('123')
        judge.release.set()
        titles.release.set()
        await e.drain()
        assert not e.promotions
        if supersede:
            assert not store.candidates()
        else:
            assert len(judge.calls) == len(titles.calls) == 1
            assert e.diagnostics['closure_promoted'] == 1
            due = store.candidates()['123']['due']
            assert not await publisher.delivered(**args, phase='final')
            await e.drain()
            assert store.candidates()['123']['due'] == due
            assert len(judge.calls) == len(titles.calls) == 1
    finally:
        judge.release.set()
        titles.release.set()
        await e.aclose()
