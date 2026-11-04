"""Counted synthetic peers: these are NOT native gateway/model coverage."""
import asyncio
from dataclasses import replace
import pytest
from thread_status.config import parse, ConfigError
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision, payload
from test_consumer_closure import SyntheticJev
from rename_clock import Clock


def vocabulary(auto=True):
    return parse({'auto_title': auto, 'triggers': {k: True for k in
                 ('user_message', 'tool_message', 'assistant_message')}, 'prefixes': [
        {'display': '[run]', 'description': 'working', 'triggers': {'user_message': 'direct', 'tool_message': 'jev'}},
        {'display': '[done]', 'description': 'done', 'triggers': {'assistant_message': 'jev'}}]})


class Judge(SyntheticJev):
    def __init__(self, rename=True):
        super().__init__()
        self.rename = rename
        self.active = self.maximum = 0

    async def decide(self, config, candidates, state):
        self.calls.append((config, candidates, state))
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        self.entered.set()
        await self.release.wait()
        self.active -= 1
        return Decision('s1' if len(candidates) > 1 else 's0' if candidates else 'NO_CHANGE', False, False, self.rename)


class Titles:
    def __init__(self):
        self.title = 'Business [42]'
        self.calls = []
        self.writes = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.proposal = 'Business [42] new topic'
        self.fail = False

    def snapshot(self, session):
        assert session == 'sid'
        return self.title

    async def generate(self, session, expected, state, context):
        self.calls.append((session, expected, state))
        self.entered.set()
        await self.release.wait()
        if self.fail:
            raise ValueError('synthetic failure')
        return self.proposal

    def commit(self, session, expected, title):
        assert session == 'sid'
        if self.title != expected:
            return False
        self.title = title
        self.writes.append((session, title))
        return True


def event(kind, id, gen, text, **kw):
    return Event('123', kind, id, gen, text, session_id='sid', turn_id='turn', **kw)


def test_auto_title_strict_default_and_shared_question():
    assert parse({}).auto_title is False
    for bad in (None, 0, 1, 'true', [], {}):
        with pytest.raises(ConfigError):
            parse({'auto_title': bad})
    state = {'title_requested': True, 'base_title': 'EP12 old topic'}
    assert 'rename' in payload(vocabulary(), (), state)['questions']
    assert 'rename' not in payload(vocabulary(False), (), state)['questions']


@pytest.mark.asyncio
@pytest.mark.parametrize('auto,rename,generations', [(False, True, 0), (True, False, 0), (True, True, 1)])
async def test_one_shared_burst_and_duplicate_final(setup, auto, rename, generations):
    store, peer, scope = setup
    judge, titles = Judge(rename), Titles()
    e = Consumer(vocabulary(auto), peer, judge, store, {'123': scope}, titles=titles, coalesce=.01)
    await e.start()
    try:
        gen = e.new_work('123')
        for kind, id, text in [('user_message', 'u1', 'new task'), ('tool_message', 't1', 'tool result'),
                               ('assistant_message', 'final', 'completed new topic')]:
            e.submit(event(kind, id, gen, text, phase='final' if id == 'final' else 'stage'))
        await e.drain()
        assert len(judge.calls) == 1
        assert len(judge.calls[0][2]['events']) == 3
        assert len(titles.calls) == len(titles.writes) == generations
        assert peer.view.name == '[done] ' + titles.title
        count = len(peer.patches)
        # Same native turn output represented again as a final flush/delivery acknowledgement.
        e.submit(event('assistant_message', 'delivery-ack', gen, 'completed new topic', phase='final'))
        await e.drain()
        assert len(judge.calls) == 1 and len(peer.patches) == count
        e.submit(event('assistant_message', 'stage2', gen, 'genuinely later stage'))
        await e.drain()
        assert len(judge.calls) == 2 and judge.maximum == 1
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('during', ['decision', 'generation'])
async def test_latest_single_followup_discards_stale(setup, during):
    store, peer, scope = setup
    judge, titles = Judge(), Titles()
    blocked = judge if during == 'decision' else titles
    blocked.release.clear()
    e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'one', gen, 'obsolete topic'))
        await blocked.entered.wait()
        for n in range(30):
            e.submit(event('assistant_message', str(n), gen, f'new topic {n}'))
        blocked.release.set()
        await e.drain()
        assert len(judge.calls) == 2 and judge.maximum == 1
        assert len(titles.writes) == 1
        assert 'new topic 29' in str(titles.calls[-1][2])
        assert len(peer.patches) == 1
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('invalidate', ['stop', 'reset', 'config', 'manual', 'session'])
async def test_inflight_generation_cannot_resurrect(setup, invalidate):
    store, peer, scope = setup
    judge, titles = Judge(), Titles()
    titles.release.clear()
    e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'one', gen, 'topic'))
        await titles.entered.wait()
        if invalidate == 'stop':
            e.stop('123')
        elif invalidate == 'reset':
            e.invalidate('123', 'reset')
        elif invalidate == 'config':
            e.configure(vocabulary(False))
        elif invalidate == 'session':
            e.new_work('123')
        else:
            titles.title = 'Human chosen title'
            peer.view = replace(peer.view, name='Human Discord title')
        titles.release.set()
        await e.drain()
        assert not titles.writes and not peer.patches
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('proposal', ['', 'x' * 101, 'two\nlines', '[done] bad', 'lost identifier'])
async def test_invalid_generation_keeps_base(setup, proposal):
    store, peer, scope = setup
    titles = Titles()
    titles.proposal = proposal
    e = Consumer(vocabulary(), peer, Judge(), store, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'one', gen, 'topic'))
        await e.drain()
        assert not titles.writes
        assert peer.view.name == '[done] Business [42]'
        assert e.diagnostics['title_generation_failed'] == 1
    finally:
        await e.aclose()


@pytest.mark.asyncio
async def test_direct_user_not_blocked_by_inflight_decision(setup):
    store, peer, scope = setup
    judge = Judge(False)
    judge.release.clear()
    e = Consumer(vocabulary(False), peer, judge, store, {'123': scope}, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('tool_message', 'one', gen, 'tool'))
        await judge.entered.wait()
        gen = e.new_work('123')
        e.submit(event('user_message', 'two', gen, 'new task'))
        for _ in range(20):
            await asyncio.sleep(0)
        assert peer.view.name == '[run] Business [42]'
        judge.release.set()
        await e.drain()
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['rename_only', 'direct_only', 'failure', 'partial'])
async def test_independent_naming_and_bounded_projection(setup, case):
    store, peer, scope = setup
    titles, judge = Titles(), Judge()
    cfg = vocabulary()
    if case == 'rename_only':
        cfg = parse({'auto_title': True, 'triggers': {'assistant_message': True}})
    if case == 'failure':
        titles.fail = True
    attempts = 0
    if case == 'partial':
        async def fail(thread, name):
            nonlocal attempts
            attempts += 1
            raise OSError('SYNTHETIC Discord failure')
        peer.rename = fail
    clock = Clock()
    e = Consumer(cfg, peer, judge, store, {'123': scope}, titles=titles, coalesce=0, attempts=2,
                 clock=clock, sleep=clock.sleep)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('user_message' if case == 'direct_only' else 'assistant_message', 'one', gen, 'topic'))
        await e.drain()
        assert len(judge.calls) == len(titles.calls) == 1
        if case == 'direct_only':
            assert judge.calls[0][1] == ()
            assert peer.view.name == '[run] Business [42] new topic'
        elif case == 'rename_only':
            assert peer.view.name == 'Business [42] new topic'
        elif case == 'failure':
            assert not titles.writes and peer.view.name == '[done] Business [42]'
        else:
            assert attempts == 1 and len(titles.writes) == 1
            assert e.diagnostics['rename_backoff'] == 1
            await clock.advance(120)
            assert attempts == 2 and len(titles.writes) == 1
            assert e.diagnostics['title_projection_partial'] == 1
            assert e.diagnostics['title_projection_verified'] == 0
        await e.drain()
        assert len(judge.calls) == len(titles.calls) == 1
    finally:
        await e.aclose()


@pytest.mark.asyncio
async def test_rename_only_preserves_actual_historical_prefix_not_cached_status(setup):
    store, peer, scope = setup
    cfg = parse({'auto_title': True, 'triggers': {'assistant_message': True}})
    store.own('[old]')
    peer.view = replace(peer.view, name='[old] [old] Business [42]')
    e = Consumer(cfg, peer, Judge(), store, {'123': scope}, titles=Titles(), coalesce=0)
    e.current_status['123'] = '[stale]'
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'one', gen, 'new topic'))
        await e.drain()
        assert peer.view.name == '[old] Business [42] new topic'
        assert len(peer.patches) == 1
    finally:
        await e.aclose()
