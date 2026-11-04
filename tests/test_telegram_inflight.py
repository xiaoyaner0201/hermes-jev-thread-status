"""In-flight Telegram probes: real Runtime/Consumer/PTB, synthetic transports only."""
import asyncio
import socket

import pytest

from rename_clock import settle
from test_telegram_state_attacks import external
from test_telegram_echo import own_echo
from test_telegram import CHAT, KEY, TARGET, RecordingBot, admitted, runtime_at, seed, update
from thread_status.engine import Event
from thread_status.jev import Decision
from thread_status.telegram_scope import target_key


@pytest.fixture(autouse=True)
def independent_loopback_only(monkeypatch):
    connect, connect_ex, dns = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo
    def check(address):
        if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise AssertionError('Independent review forbids external socket')
    def guarded_connect(self, address):
        check(address)
        return connect(self, address)
    def guarded_connect_ex(self, address):
        check(address)
        return connect_ex(self, address)
    def guarded_dns(host, *args, **kwargs):
        if host not in ('127.0.0.1', '::1', 'localhost', None):
            raise AssertionError('Independent review forbids external DNS')
        return dns(host, *args, **kwargs)
    monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded_connect_ex)
    monkeypatch.setattr(socket, 'getaddrinfo', guarded_dns)


@pytest.mark.asyncio
@pytest.mark.parametrize('pause_at', ['decision', 'generation', 'auxiliary'])
async def test_equal_external_fences_inflight_business_assessment(tmp_path, pause_at):
    entered, release = asyncio.Event(), asyncio.Event()
    class Judge:
        async def decide(self, *args):
            if pause_at == 'decision':
                entered.set()
                await release.wait()
            return Decision('NO_CHANGE', False, False, rename=True, ambiguous=pause_at == 'auxiliary')
        async def aclose(self):
            pass
    class Titles:
        title = 'Business #42'
        def __init__(self):
            self.commits = []
        def snapshot(self, session):
            return self.title
        async def generate(self, *args):
            if pause_at == 'generation':
                entered.set()
                await release.wait()
            return 'Business #42 approved new topic'
        def commit(self, session, snapshot, proposal):
            assert snapshot == self.title
            self.commits.append(proposal)
            self.title = proposal
            return True
    class Auxiliary:
        async def assess(self, *args):
            entered.set()
            await release.wait()
            return 'NO_CHANGE', 'Business #42 approved new topic'
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        titles = Titles()
        rt.consumer.titles, rt.consumer.jev = titles, Judge()
        if pause_at == 'auxiliary':
            rt.consumer.auxiliary = Auxiliary()
        peer = rt.consumer.peer
        old = peer.names[TARGET]
        assert peer.business_projection_allowed(TARGET)
        assert rt.consumer.submit(Event(TARGET, 'assistant_message', 'assessment', rt.consumer.generations[TARGET],
                                        'Synthetic new topic', session_id='sid', turn_id='turn'))
        await asyncio.wait_for(entered.wait(), 2)
        assert all(attempt.finished for attempt in peer.attempts[TARGET])
        assert not rt.consumer.rename_pending
        await rt.observe(external(20, old.name, 'human'), None)
        await settle()
        assert peer.names[TARGET].external and not peer.business_projection_allowed(TARGET)
        release.set()
        await rt.consumer.drain()
        await settle()
        await clock.advance(max(2, rt.consumer._rename_due(TARGET) - clock()))
        print('RESULT', pause_at, 'commits', titles.commits, 'writes', bot.writes,
              'external', peer.names[TARGET].external,
              'projection_allowed', peer.business_projection_allowed(TARGET))
        assert not titles.commits, 'in-flight business proposal committed after external ownership revocation'
        assert peer.names[TARGET].name == old.name
        assert all('approved new topic' not in name for _, _, name in bot.writes)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['human', 'other_bot', 'native_writer', 'anonymous', 'sender_chat'])
async def test_equal_external_without_inflight_blocks_business_not_prefixes(tmp_path, kind):
    from thread_status.jev import Decision
    class Judge:
        async def decide(self, *args):
            return Decision('s0', False, False, rename=True)
        async def aclose(self):
            pass
    class Titles:
        def snapshot(self, session):
            return 'Business #42'
        async def generate(self, *args):
            raise AssertionError('external lineage must not generate business names')
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        peer = rt.consumer.peer
        assert not rt.jobs and not rt.consumer.rename_jobs
        known = peer.names[TARGET]
        await rt.observe(external(20, known.name, kind), None)
        await settle()
        assert peer.names[TARGET] is not known
        assert peer.names[TARGET].external and not peer.awaiting_name(TARGET)
        assert not peer.business_projection_allowed(TARGET)
        rt.store.project_business(TARGET, 'Business #42')
        rt.consumer.titles, rt.consumer.jev = Titles(), Judge()
        rt.consumer.submit(Event(TARGET, 'assistant_message', 'final', rt.consumer.generations[TARGET],
                                 'Synthetic final', session_id='sid', turn_id='turn'))
        await rt.consumer.drain()
        assert rt.consumer.diagnostics['projection_business_unowned'] == 1
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        await clock.advance(2)
        assert bot.writes[-1][2] == '[已暂停] Business #42'
        await rt.observe(update(30), None)
        await admitted(rt, 30)
        await clock.advance(2)
        assert bot.writes[-1][2] == '[执行中] Business #42'
        assert peer.names[TARGET].external and not peer.business_projection_allowed(TARGET)


@pytest.mark.asyncio
async def test_duplicate_service_does_not_bump_or_discard_new_pending(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        peer = rt.consumer.peer
        observation = external(20, peer.names[TARGET].name, 'human')
        await rt.observe(observation, None)
        await settle()
        known, serial = peer.names[TARGET], peer.serial
        versions = dict(rt.service_versions)
        event = Event(TARGET, 'user_message', 'synthetic approved', rt.consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
        await rt.consumer._rename(event, rt.config, prefix, base='Do not dispatch this probe', expected=known.name)
        pending = rt.consumer.rename_pending[TARGET]
        for _ in range(10):
            await rt.observe(observation, None)
        assert peer.names[TARGET] is known and peer.serial == serial
        assert rt.service_versions == versions
        assert rt.consumer.rename_pending[TARGET] is pending
        # Cancel the synthetic proposal; this probe only tests ingress dedup.
        rt.consumer.rename_pending.pop(TARGET)


@pytest.mark.asyncio
@pytest.mark.parametrize('echo_before_ack', [False, True])
async def test_own_echo_after_equal_external_does_not_restore_business(tmp_path, monkeypatch, echo_before_ack):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        old = peer.names[TARGET]
        if echo_before_ack:
            async def edit(self, **kwargs):
                await rt.observe(external(20, old.name, 'human'), None)
                await rt.observe(own_echo(21, kwargs['name']), None)
                return True
            with monkeypatch.context() as m:
                m.setattr(RecordingBot, 'edit_forum_topic', edit)
                await peer.rename(TARGET, '[run] Proposed business')
        else:
            await peer.rename(TARGET, '[run] Proposed business')
            await rt.observe(external(20, '[run] Proposed business', 'human'), None)
            await rt.observe(own_echo(21, '[run] Proposed business'), None)
        assert peer.names[TARGET].external
        assert peer.awaiting_name(TARGET)
        assert not peer.business_projection_allowed(TARGET)
        expected = old.name if echo_before_ack else '[run] Proposed business'
        assert peer.names[TARGET].name == expected
        await rt.observe(external(22, expected, 'human'), None)
        assert not peer.awaiting_name(TARGET)
        assert peer.names[TARGET].external and not peer.business_projection_allowed(TARGET)


async def evict_target(rt, clock):
    await seed(rt)
    await rt.observe(update(), None)
    await admitted(rt)
    await clock.advance(2)
    assert rt.consumer._scope_idle(TARGET)
    old_name = rt.consumer.peer.names[TARGET].name
    rt.consumer.dynamic_limit = 1
    await rt.observe(update(30, thread=24), None)
    scope = await rt._ensure_enrolled({'chat_id': CHAT, 'thread_id': '24', 'chat_type': 'forum'})
    assert scope.thread == target_key(CHAT, '24') and TARGET not in rt.scopes
    return old_name


def retired_rows(rt):
    peer = rt.consumer.peer
    return {'names': TARGET in peer.names, 'attempts': TARGET in peer.attempts,
            'uncertain': TARGET in peer.uncertain, 'service_versions': TARGET in rt.service_versions,
            'observed': any(k[0] == TARGET for k in rt.observed),
            'waiting': any(k[0] == TARGET for k in rt.waiting)}


@pytest.mark.asyncio
async def test_late_own_echo_after_actual_eviction_must_not_resurrect_state(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        old_name = await evict_target(rt, clock)
        assert not any(retired_rows(rt).values())
        count = len(bot.writes)
        # This is the delayed service message for the acknowledged, now-retired
        # prefix write. No new human observation/admission or new enrollment.
        await rt.observe(own_echo(20, old_name), None)
        await settle()
        rows = retired_rows(rt)
        assert len(bot.writes) == count and rt.diagnostics['telegram_observer_failed'] == 0
        assert not any(rows.values()), ('late own echo resurrected retired state', rows)


@pytest.mark.asyncio
async def test_late_echo_after_completed_unload_is_ignored(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.consumer.peer.rename(TARGET, '[run] Business #42')
        rt.unload()
        await settle()
        await rt.close_task
        assert not any(retired_rows(rt).values())
        await rt.observe(own_echo(20, '[run] Business #42'), None)
        await rt.observe(update(21, name='Late external observation'), None)
        assert not any(retired_rows(rt).values())
        assert rt.diagnostics['telegram_observer_failed'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('result_after_cancel', ['ack', 'failure'])
async def test_unload_joins_cancel_resistant_writer_before_clear(tmp_path, monkeypatch, result_after_cancel):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        entered, canceled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def edit(self, **kwargs):
            await rt.observe(own_echo(20, kwargs['name']), None)
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                canceled.set()
                await release.wait()
                if result_after_cancel == 'failure':
                    raise ValueError('late synthetic failure')
                return True
        with monkeypatch.context() as m:
            m.setattr(RecordingBot, 'edit_forum_topic', edit)
            job = rt._spawn_enrollment(peer.rename, TARGET, '[run] Business #42')
            await asyncio.wait_for(entered.wait(), 2)
            rt.unload()
            await asyncio.wait_for(canceled.wait(), 2)
            assert not job.done() and TARGET in peer.names
            release.set()
            await rt.close_task
            assert job.done()
        assert not any(retired_rows(rt).values())
        await rt.observe(own_echo(21, '[run] Business #42'), None)
        assert not any(retired_rows(rt).values())


@pytest.mark.asyncio
async def test_busy_writer_prevents_dynamic_eviction_until_join(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        entered, release = asyncio.Event(), asyncio.Event()
        async def edit(self, **kwargs):
            entered.set()
            await release.wait()
            return True
        rt.consumer.dynamic_limit = 1
        event = Event(TARGET, 'user_message', 'in flight', rt.consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[已暂停]')
        rt.consumer._set_status(event, prefix)
        with monkeypatch.context() as m:
            m.setattr(RecordingBot, 'edit_forum_topic', edit)
            job = rt._spawn_enrollment(rt.consumer._rename, event, rt.config, prefix)
            await asyncio.wait_for(entered.wait(), 2)
            try:
                assert not rt.consumer._scope_idle(TARGET)
                await rt.observe(update(30, thread=24), None)
                scope = await rt._ensure_enrolled({'chat_id': CHAT, 'thread_id': '24', 'chat_type': 'forum'})
                assert scope is None and TARGET in rt.scopes
            finally:
                release.set()
                await job
        await clock.advance(2)
        assert rt.consumer._scope_idle(TARGET)
        scope = await rt._ensure_enrolled({'chat_id': CHAT, 'thread_id': '24', 'chat_type': 'forum'})
        assert scope is not None and not any(retired_rows(rt).values())


@pytest.mark.asyncio
async def test_ingress_caches_all_bounded(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        for i in range(1150):
            topic = 100 + i
            target = target_key(CHAT, str(topic))
            await rt.observe(update(1, thread=topic, name='Created', created=True), None)
            await rt.observe(update(10, thread=topic), None)
            rt._enqueue_admission({'chat_id': CHAT, 'thread_id': str(topic), 'chat_type': 'forum'}, '', '999', 'Waiting')
            await rt.consumer.peer.rename(target, '[run] Created')
            rt.consumer.peer._park(target, 'synthetic')
        peer = rt.consumer.peer
        assert all(len(rows) <= 1024 for rows in (rt.service_versions, rt.observed, peer.names, peer.attempts, peer.uncertain))
        assert len(rt.waiting) <= 128
        assert all(len(attempts) <= 8 for attempts in peer.attempts.values())
        assert not rt.scopes
        print('BOUNDS', {name: len(getattr(rt, name)) for name in ('service_versions', 'observed', 'waiting')},
              {name: len(getattr(peer, name)) for name in ('names', 'attempts', 'uncertain')})
