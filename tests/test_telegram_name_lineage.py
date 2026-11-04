"""Additional equal-name lineage and coherent retirement checks; synthetic only."""
import asyncio

import pytest

from rename_clock import settle
from test_telegram_echo import own_echo
from test_telegram import CHAT, TARGET, RecordingBot, admitted, runtime_at, seed, update
from thread_status.engine import Event
from thread_status.telegram_peer import UnknownTopicName
from thread_status.telegram_scope import target_key


@pytest.mark.asyncio
async def test_peer_forget_is_coherent_idempotent_and_target_local(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        other = target_key(CHAT, '24')
        peer.observe_name(other, 'Other business', created=True)
        for target in (TARGET, other):
            await peer.rename(target, '[run] Business')
            peer._park(target, 'synthetic')
            peer.messages[(target, '10')] = {'content': 'Synthetic identity'}
        other_name = peer.names[other]
        peer.forget(TARGET)
        peer.forget(TARGET)
        assert TARGET not in peer.names
        assert TARGET not in peer.attempts
        assert TARGET not in peer.uncertain
        assert (TARGET, '10') not in peer.messages
        assert peer.awaiting_name(TARGET)
        with pytest.raises(UnknownTopicName, match='name_unobserved'):
            await peer.get_thread(TARGET)
        assert peer.names[other] is other_name
        assert other in peer.attempts and other in peer.uncertain
        assert (other, '10') in peer.messages
        peer.clear()
        peer.clear()
        assert not any((peer.names, peer.attempts, peer.uncertain, peer.messages))
        assert peer.awaiting_name(other)


@pytest.mark.asyncio
async def test_capacity_eviction_forgets_name_identity_and_version_before_reenrollment(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        peer = rt.consumer.peer
        await rt.observe(own_echo(20, 'Unknown own edit'), None)
        rt.waiting[(TARGET, '999')] = ({}, '', '999', 'Synthetic waiting')
        rt.consumer.dynamic_limit = 1
        other = target_key(CHAT, '24')
        await rt.observe(update(30, thread=24), None)
        peer.observe_name(other, 'Other business', created=True)
        scope = await rt._ensure_enrolled({'chat_id': CHAT, 'thread_id': '24', 'chat_type': 'forum'})
        assert scope.thread == other and TARGET not in rt.scopes
        assert TARGET not in rt.service_versions
        assert all(key[0] != TARGET for key in rt.observed)
        assert all(key[0] != TARGET for key in rt.waiting)
        assert TARGET not in peer.names and TARGET not in peer.attempts and TARGET not in peer.uncertain
        with pytest.raises(UnknownTopicName, match='name_unobserved'):
            await peer.get_thread(TARGET)
        assert peer.names[other].name == 'Other business'
        assert (other, '30') in rt.observed
        # Fresh enrollment cannot reuse the evicted name; a newly observed service
        # message can bootstrap again without a stale service-version watermark.
        await rt.observe(update(31), None)
        scope = await rt._ensure_enrolled({'chat_id': CHAT, 'thread_id': '23', 'chat_type': 'forum'})
        assert scope.thread == TARGET
        assert peer.awaiting_name(TARGET)
        await seed(rt, 'Fresh business')
        assert (await peer.get_thread(TARGET)).name == 'Fresh business'
        assert not peer.attempts and not peer.uncertain


@pytest.mark.asyncio
async def test_unload_clears_peer_only_after_cancelled_writer_finishes(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        entered = asyncio.Event()
        async def edit(self, **kwargs):
            await rt.observe(own_echo(20, kwargs['name']), None)
            entered.set()
            await asyncio.Event().wait()
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        job = rt._spawn_enrollment(peer.rename, TARGET, '[run] In flight')
        await asyncio.wait_for(entered.wait(), timeout=2)
        attempt = peer.attempts[TARGET][-1]
        original_clear = peer.clear
        cleared = []
        def clear():
            assert job.done() and job.cancelled()
            assert attempt.finished and not attempt.acknowledged
            assert peer.uncertain_reason(TARGET) == 'own_echo_unacknowledged'
            original_clear()
            cleared.append(True)
        with monkeypatch.context() as patcher:
            patcher.setattr(peer, 'clear', clear)
            rt.unload()
            await settle()
            assert rt.close_task is not None
            await rt.close_task
        assert cleared == [True]
        assert not any((peer.names, peer.attempts, peer.uncertain, peer.messages,
                        rt.service_versions, rt.observed, rt.waiting))
        with pytest.raises(UnknownTopicName, match='name_unobserved'):
            await peer.get_thread(TARGET)


@pytest.mark.asyncio
async def test_equal_external_edit_clears_pending_business_but_duplicate_version_does_not_repeat(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        peer = rt.consumer.peer
        old = peer.names[TARGET]
        event = Event(TARGET, 'user_message', 'approved', rt.consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
        await rt.consumer._rename(event, rt.config, prefix, base='Approved B', expected=old.name)
        pending = rt.consumer.rename_pending[TARGET]
        assert pending.base == 'Approved B' and pending.business_lineage is not None
        external = update(20, name=old.name)
        await rt.observe(external, None)
        known = peer.names[TARGET]
        assert known is not old and known.revision > old.revision and known.external
        pending = rt.consumer.rename_pending[TARGET]
        assert pending.base is None and pending.expected is None and pending.business_lineage is None
        await rt.observe(external, None)
        assert peer.names[TARGET] is known
        await settle()
        await clock.advance(2)
        assert all(write[2] != '[执行中] Approved B' for write in bot.writes)


@pytest.mark.asyncio
async def test_equal_created_name_keeps_bootstrap_rules(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        known = peer.names[TARGET]
        await rt.observe(update(2, name=known.name, created=True), None)
        assert peer.names[TARGET] is known and not known.external
        await rt.observe(update(3, name=known.name), None)
        external = peer.names[TARGET]
        assert external is not known and external.external
        await rt.observe(update(4, name=external.name, created=True), None)
        assert peer.names[TARGET] is external and external.external
