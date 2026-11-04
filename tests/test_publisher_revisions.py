"""F2: verified message edits have current, ordered identity, including reversion."""
import asyncio

import pytest

from thread_status.closure import Closure
from thread_status.config import parse
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from thread_status.publisher import Publisher
from test_consumer_closure import facts
from test_preserved_evidence_regressions import Judge, vocabulary
from test_tail_titles import Titles


@pytest.mark.asyncio
@pytest.mark.parametrize('native', [False, True])
async def test_reversion_revokes_then_fresh_final_uses_own_receipt(setup, monkeypatch, native):
    store, peer, scope = setup
    cfg = vocabulary()
    clock = [101.]
    c = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                enabled=True, exclusive_writer=True, clock=lambda: clock[0])
    judge = Judge(Decision('NO_CHANGE', False, False), Decision('s0', True, True),
                  Decision('NO_CHANGE', False, False), Decision('s1', True, True))
    e = Consumer(cfg, peer, judge, store, {'123': scope}, closure=c, coalesce=0)
    publisher = Publisher(e, peer, 'approved', 'bot')
    body, stamp = ['retain for review'], [100.]

    async def observed(thread, message):
        return {'id': message, 'author_id': 'bot', 'bot': True,
                'content': body[0], 'delivered_at': stamp[0]}

    peer.get_message = observed
    monkeypatch.setattr('thread_status.publisher.time.time', lambda: clock[0])
    await e.start()
    try:
        gen = e.new_work('123')
        args = dict(thread='123', task='task-1', message='10', generation=gen, phase='final')
        if native:
            args.update(session_id='sid', turn_id='turn')
        assert await publisher.delivered(**args, body=body[0])
        await e.drain()
        body[0], stamp[0] = 'finished', 101.
        assert await publisher.delivered(**args, body=body[0])
        await e.drain()
        assert store.candidates()['123']['due'] == 111.
        clock[0], stamp[0], body[0] = 102., 102., 'retain for review'
        assert await publisher.delivered(**args, body=body[0])
        assert not store.candidates()  # Revocation at admission, before assessment.
        await e.drain()
        assert judge.calls == 3
        assert not await publisher.delivered(**args, body=body[0])
        clock[0] = 112.
        await c.tick()
        assert not peer.view.archived
        clock[0], stamp[0], body[0] = 113., 113., 'finished and handed off'
        args['message'] = '12'
        assert await publisher.delivered(**args, body=body[0])
        await e.drain()
        assert store.candidates()['123']['message'] == '12'
        assert store.candidates()['123']['due'] == 1113.
        clock[0] = 1113.
        await c.tick()
        assert peer.view.archived and judge.calls == 4
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('old_body', ['old positive', 'new negative'])
async def test_stale_concurrent_get_completion_rejected(setup, monkeypatch, native, old_body):
    store, peer, scope = setup
    cfg, judge = vocabulary(), Judge(Decision('NO_CHANGE', False, False))
    c = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                enabled=True, exclusive_writer=True, clock=lambda: 103.)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, closure=c, coalesce=0)
    entered, release = asyncio.Event(), asyncio.Event()
    count = 0

    async def observed(thread, message):
        nonlocal count
        count += 1
        first = count == 1
        result = {'id': message, 'author_id': 'bot', 'bot': True,
                  'content': old_body if first else 'new negative', 'delivered_at': 100. if first else 102.}
        if first:
            entered.set()
            await release.wait()
        return result

    peer.get_message = observed
    monkeypatch.setattr('thread_status.publisher.time.time', lambda: 103.)
    await e.start()
    args = dict(thread='123', task='task-1', message='10', generation=e.new_work('123'), phase='final')
    if native:
        args.update(session_id='sid', turn_id='turn')
    first = Publisher(e, peer, 'approved', 'bot')
    second = Publisher(e, peer, 'approved', 'bot')
    task = asyncio.create_task(first.delivered(**args, body=old_body))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert await second.delivered(**args, body='new negative')
        await e.drain()
        before = e.revisions['123']
        release.set()
        assert not await task
        await e.drain()
        assert judge.calls == 1 and e.revisions['123'] == before
        assert e.diagnostics['publisher_stale_revision'] == 1
        assert not store.candidates() and not peer.view.archived
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('edited', [False, True])
async def test_unchanged_stage_final_promotion_has_no_extra_title_or_judge_call(setup, monkeypatch, native, edited):
    store, peer, scope = setup
    cfg = parse({'auto_title': True, 'triggers': {'assistant_message': True}, 'prefixes': [
        {'display': '[done]', 'description': 'done', 'triggers': {'assistant_message': 'jev'},
         'auto_close': True, 'auto_close_delay_seconds': 1000}]})
    titles, judge = Titles(), Judge(Decision('s0', True, True, True), Decision('s0', True, True, True))
    c = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                enabled=True, exclusive_writer=True, clock=lambda: 103.)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, closure=c, titles=titles, coalesce=0)
    stamp, body = [100.], ['finished']

    async def observed(thread, message):
        return {'id': message, 'author_id': 'bot', 'bot': True,
                'content': body[0], 'delivered_at': stamp[0]}

    peer.get_message = observed
    monkeypatch.setattr('thread_status.publisher.time.time', lambda: 103.)
    publisher = Publisher(e, peer, 'approved', 'bot')
    await e.start()
    try:
        gen = e.new_work('123')
        args = dict(thread='123', task='task-1', message='10', generation=gen, body='finished')
        if native:
            args.update(session_id='sid', turn_id='turn')
            assert e.submit(Event('123', 'assistant_message', 'native-stage', gen, 'finished',
                                  session_id='sid', turn_id='turn'))
        else:
            assert await publisher.delivered(**args, phase='stage')
        await e.drain()
        stamp[0] = 101.  # Same representation, later observation, not another semantic revision.
        assert await publisher.delivered(**args, phase='final')
        await e.drain()
        assert judge.calls == 1
        assert len(titles.calls) == len(titles.writes) == int(native)
        assert store.candidates()['123']['due'] == 1101.
        assert e.diagnostics['closure_promoted'] == 1
        if edited:
            stamp[0], body[0], args['body'] = 102., 'finished after review', 'finished after review'
            titles.proposal = 'Business [42] reviewed topic'
            assert await publisher.delivered(**args, phase='stage')
            assert not store.candidates()
            await e.drain()
            assert await publisher.delivered(**args, phase='final')
            await e.drain()
            assert judge.calls == 2
            assert len(titles.calls) == len(titles.writes) == 2 * int(native)
            assert store.candidates()['123']['due'] == 1102.
        stamp[0] = 102.
        assert not await publisher.delivered(**args, phase='final')
        await e.drain()
        assert judge.calls == 1 + int(edited)
        assert store.candidates()['123']['due'] == (1102. if edited else 1101.)
    finally:
        await e.aclose()
