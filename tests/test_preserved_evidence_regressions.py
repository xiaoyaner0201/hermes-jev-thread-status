"""R2/R4 were already fixed at ec9e5ed; strengthen regressions without rewriting them."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from thread_status.closure import Closure, Receipt
from thread_status.config import parse
from thread_status.discord_peer import DiscordPeer
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from thread_status.publisher import Publisher
from test_consumer_closure import facts


def vocabulary():
    return parse({'triggers': {'assistant_message': True}, 'prefixes': [
        {'display': '[done]', 'description': 'done', 'triggers': {'assistant_message': 'jev'},
         'auto_close': True, 'auto_close_delay_seconds': 10},
        {'display': '[handoff]', 'description': 'handoff', 'triggers': {'assistant_message': 'jev'},
         'auto_close': True, 'auto_close_delay_seconds': 1000}]})


class Judge:
    def __init__(self, *decisions):
        self.decisions = iter(decisions)
        self.calls = 0

    async def decide(self, *args):
        self.calls += 1
        return next(self.decisions)

    async def aclose(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize('choice', ['NO_CHANGE', 's0', 's1'])
async def test_new_negative_revision_revokes_then_new_positive_has_own_delay(setup, choice):
    store, peer, scope = setup
    clock = [101.]
    config = vocabulary()
    c = Closure(store, peer, {'123': scope}, config, lambda _: facts(),
                enabled=True, exclusive_writer=True, clock=lambda: clock[0])
    judge = Judge(Decision('s0', True, True), Decision(choice, False, False), Decision('s1', True, True))
    e = Consumer(config, peer, judge, store, {'123': scope}, closure=c, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        old_receipt = Receipt('123', 'task-1', 'synthetic', '10', 100., gen, 'final')
        e.submit(Event('123', 'assistant_message', 'old', gen, 'finished', phase='final', receipt=old_receipt))
        await e.drain()
        assert store.candidates()['123']['due'] == 110.
        e.submit(Event('123', 'assistant_message', 'new', gen, 'keep open; new evidence'))
        # Revocation happens at admission, not only after the model settles.
        assert not store.candidates()
        await e.drain()
        clock[0] = 111.
        await c.tick()
        assert not peer.view.archived
        fresh = Receipt('123', 'task-1', 'synthetic', '12', 111., gen, 'final')
        e.submit(Event('123', 'assistant_message', 'fresh', gen, 'fresh positive completion',
                       phase='final', receipt=fresh))
        await e.drain()
        assert store.candidates()['123']['due'] == 1111.
        assert store.candidates()['123']['message'] == '12'
        clock[0] = 1110.
        await c.tick()
        assert not peer.view.archived
        clock[0] = 1111.
        await c.tick()
        assert peer.view.archived and judge.calls == 3
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['stage', 'final'])
async def test_verified_same_message_edit_is_new_evidence_and_retries_deduplicate(setup, monkeypatch, phase):
    store, peer, scope = setup
    config = vocabulary()
    c = Closure(store, peer, {'123': scope}, config, lambda _: facts(),
                enabled=True, exclusive_writer=True, clock=lambda: 101.)
    judge = Judge(Decision('s0', True, True), Decision('NO_CHANGE', False, False))
    e = Consumer(config, peer, judge, store, {'123': scope}, closure=c, coalesce=0)
    # Use the actual DiscordPeer representation of created_at/edited_at rather
    # than accepting an unverified edit timestamp from publisher arguments.
    message = SimpleNamespace(id=10, author=SimpleNamespace(id=42, bot=True),
                              content='finished', created_at=datetime.fromtimestamp(100., timezone.utc),
                              edited_at=None)

    class Channel:
        async def fetch_message(self, identity):
            assert identity == 10
            return message

    reader = DiscordPeer(None)

    async def thread(identity):
        assert identity == '123'
        return Channel()

    reader._thread = thread
    peer.get_message = reader.get_message
    monkeypatch.setattr('thread_status.publisher.time.time', lambda: 101.)
    publisher = Publisher(e, peer, 'approved-synthetic', '42')
    await e.start()
    try:
        gen = e.new_work('123')
        args = dict(thread='123', task='task-1', message='10', generation=gen)
        assert await publisher.delivered(**args, body='finished', phase='final')
        await e.drain()
        assert store.candidates()['123']['due'] == 110.
        assert not await publisher.delivered(**args, body='finished', phase='final')
        assert judge.calls == 1
        message.content = 'Correction: incomplete; keep this open'
        message.edited_at = datetime.fromtimestamp(101., timezone.utc)
        # Incorrect author/body never acquires trust or cancels the candidate.
        message.author.id = 99
        assert not await publisher.delivered(**args, body=message.content, phase=phase)
        assert store.candidates()['123']['due'] == 110.
        message.author.id = 42
        observed = await peer.get_message('123', '10')
        assert observed['delivered_at'] == 101.
        assert await publisher.delivered(**args, body=message.content, phase=phase)
        assert not store.candidates()
        await e.drain()
        assert not await publisher.delivered(**args, body=message.content, phase=phase)
        await e.drain()
        assert judge.calls == 2 and not store.candidates()
        e.new_work('123')
        assert not await publisher.delivered(**args, body=message.content, phase=phase)
        assert judge.calls == 2
    finally:
        await e.aclose()
