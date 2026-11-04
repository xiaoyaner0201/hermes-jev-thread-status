"""Synthetic state-machine probes; no external transport."""
import itertools

import pytest
from telegram import Chat, ForumTopicEdited, Message, Update, User
from telegram.error import BadRequest, RetryAfter, TimedOut
from telegram.ext import Application

from rename_clock import settle
from test_telegram import TARGET, KEY, CHAT, RecordingBot, runtime_at, seed, update, admitted
from test_telegram_echo import own_echo
from thread_status.engine import Event
from thread_status.telegram_peer import UnknownTopicName
from thread_status.telegram_scope import target_key


def external(mid, name, kind):
    template = update(mid).message
    kwargs = {'from_user': User(42, 'External', kind == 'other_bot')}
    if kind == 'native_writer':
        kwargs = {'from_user': User(98, 'Different native writer', True)}
    if kind == 'anonymous':
        kwargs = {'from_user': None}
    if kind == 'sender_chat':
        kwargs = {'from_user': User(99, 'Synthetic bot', True),
                  'sender_chat': Chat(int(CHAT), 'supergroup')}
    return Update(mid, message=Message(mid, template.date, template.chat,
                  message_thread_id=23, is_topic_message=True,
                  forum_topic_edited=ForumTopicEdited(name=name), **kwargs))


@pytest.mark.asyncio
@pytest.mark.parametrize('order', list(itertools.permutations(range(3))))
async def test_same_name_every_echo_order_parks(tmp_path, order):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        names = ['[run] A', '[run] B', '[run] A']
        for name in names:
            await peer.rename(TARGET, name)
        baseline = peer.names[TARGET].name
        for mid, idx in enumerate(order, 20):
            await rt.observe(own_echo(mid, names[idx]), None)
        assert peer.awaiting_name(TARGET)
        assert peer.names[TARGET].name == baseline
        with pytest.raises(UnknownTopicName):
            await peer.get_thread(TARGET)
        assert len(bot.writes) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('early', [False, True])
@pytest.mark.parametrize('result', ['timeout', 'retry', 'false', 'not_modified'])
async def test_failed_and_equality_echoes(tmp_path, monkeypatch, early, result):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        async def edit(self, **kwargs):
            if early:
                await rt.observe(own_echo(20, kwargs['name']), None)
            if result == 'false':
                return False
            raise {'timeout': TimedOut(), 'retry': RetryAfter(180),
                   'not_modified': BadRequest('Topic_not_modified')}[result]
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        if result == 'not_modified':
            await peer.rename(TARGET, '[run] B')
        else:
            with pytest.raises((TimedOut, RetryAfter, ValueError)):
                await peer.rename(TARGET, '[run] B')
        if not early:
            await rt.observe(own_echo(20, '[run] B'), None)
        if result == 'not_modified':
            assert not peer.awaiting_name(TARGET)
            assert peer.names[TARGET].name == '[run] B'
            assert peer.attempts[TARGET][-1].acknowledged
        else:
            assert peer.awaiting_name(TARGET)
            assert peer.names[TARGET].name == 'Business #42'
            assert not peer.business_projection_allowed(TARGET)


@pytest.mark.asyncio
async def test_evicted_echo_remains_parked_after_retained_echoes(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        for i in range(12):
            await peer.rename(TARGET, f'[run] B{i}')
        assert len(peer.attempts[TARGET]) == 8
        await rt.observe(own_echo(20, '[run] B0'), None)
        for i in range(4, 12):
            await rt.observe(own_echo(21 + i, f'[run] B{i}'), None)
            assert peer.awaiting_name(TARGET)
        assert peer.names[TARGET].name == '[run] B11'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['human', 'other_bot', 'native_writer', 'anonymous', 'sender_chat'])
async def test_external_matching_current_attempt_revokes_ownership(tmp_path, kind):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        await peer.rename(TARGET, '[run] A')
        await rt.observe(external(20, '[run] A', kind), None)
        assert not peer.business_projection_allowed(TARGET), 'same text must not confer own-bot attribution on external actor'
        assert peer.names[TARGET].external


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['human', 'other_bot', 'native_writer', 'anonymous', 'sender_chat'])
async def test_external_different_attempt_name_is_external(tmp_path, kind):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        await peer.rename(TARGET, '[run] A')
        await peer.rename(TARGET, '[run] B')
        await rt.observe(external(20, '[run] A', kind), None)
        assert not peer.business_projection_allowed(TARGET)
        assert peer.names[TARGET].external
        assert not peer.awaiting_name(TARGET)


@pytest.mark.asyncio
@pytest.mark.parametrize('restore_previous', [False, True])
async def test_human_edit_during_inflight_own_echo_fences_ack(tmp_path, monkeypatch, restore_previous):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        peer = rt.consumer.peer
        old_name = peer.names[TARGET].name
        human_name = old_name if restore_previous else 'Human-selected C'
        original = RecordingBot.edit_forum_topic
        async def edit(self, chat_id, message_thread_id, name=None, **kwargs):
            result = await original(self, chat_id, message_thread_id, name=name, **kwargs)
            # The server applied B, then a human chose A/C, all before B's ack arrives.
            await rt.observe(own_echo(20, name), None)
            await rt.observe(external(21, human_name, 'human'), None)
            return result
        with monkeypatch.context() as m:
            m.setattr(RecordingBot, 'edit_forum_topic', edit)
            event = Event(TARGET, 'user_message', 'approved', rt.consumer.generations[TARGET], '')
            prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
            await rt.consumer._rename(event, rt.config, prefix, base='Approved B', expected=old_name)
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        # A correctly fenced ack can cause rename_not_verified backoff; honor it.
        await clock.advance(max(2, rt.consumer._rename_due(TARGET) - clock()))
        expected = '[已暂停] ' + ('Business #42' if restore_previous else 'Human-selected C')
        assert bot.writes[-1][2] == expected, ('stale acknowledgement replaced observed human name', bot.writes)
        assert not peer.business_projection_allowed(TARGET)


@pytest.mark.asyncio
async def test_real_ptb_uninitialized_identity_is_local_and_parks(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        app = Application.builder().bot(bot).build()
        bot._bot_user = None
        assert not app._initialized
        with pytest.raises(RuntimeError):
            _ = app.bot.id
        async def forbidden(*args, **kwargs):
            raise AssertionError('observer tried get_me')
        monkeypatch.setattr(RecordingBot, 'get_me', forbidden)
        rt.native = app
        await rt.observe(own_echo(20, 'Unknown'), None)
        assert rt.consumer.peer.uncertain_reason(TARGET) == 'bot_identity_unavailable'
        assert rt.diagnostics['telegram_observer_failed'] == 0
        assert not bot.writes


@pytest.mark.asyncio
async def test_new_maps_bounded_and_name_eviction_clears_related_state(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        peer = rt.consumer.peer
        for i in range(1100):
            target = target_key(CHAT, str(100 + i))
            peer.observe_name(target, 'A', created=True)
            for j in range(10):
                await peer.rename(target, f'B{j}')
            peer._park(target, 'synthetic')
        assert len(peer.names) <= 1024
        assert len(peer.attempts) <= 1024
        assert len(peer.uncertain) <= 1024
        assert all(len(a) <= 8 for a in peer.attempts.values())
        oldest = target_key(CHAT, '100')
        assert oldest not in peer.names and oldest not in peer.attempts and oldest not in peer.uncertain


@pytest.mark.asyncio
async def test_scope_eviction_clears_new_target_maps(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        peer = rt.consumer.peer
        await rt.observe(own_echo(20, 'Unknown own edit'), None)
        assert rt.consumer._scope_idle(TARGET)
        rt.consumer.dynamic_limit = 1
        await rt.observe(update(30, thread=24), None)
        scope = await rt._ensure_enrolled({'chat_id': CHAT, 'thread_id': '24', 'chat_type': 'forum'})
        assert scope is not None and TARGET not in rt.scopes
        retained = {'attempts': TARGET in peer.attempts, 'uncertain': TARGET in peer.uncertain}
        assert not any(retained.values()), ('evicted target retains peer state', retained)


@pytest.mark.asyncio
async def test_unload_clears_new_maps(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        await peer.rename(TARGET, '[run] A')
        await rt.observe(own_echo(20, 'Unknown own edit'), None)
        rt.unload()
        await settle()
        if rt.close_task:
            await rt.close_task
        retained = {'attempts': len(peer.attempts), 'uncertain': len(peer.uncertain)}
        assert not any(retained.values()), ('unload retains peer state', retained)
