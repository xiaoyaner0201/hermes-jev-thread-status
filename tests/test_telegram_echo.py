"""Independent review probes; actual engine/PTB, synthetic bot only."""
import asyncio
from contextlib import asynccontextmanager

from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram import ForumTopicEdited, Message, Update, User
from telegram.ext import Application, TypeHandler

from rename_clock import settle
from test_telegram import TARGET, KEY, RecordingBot, runtime_at, seed, update, admitted
from test_telegram_boundaries import telegram_context

from thread_status.engine import Consumer, Event
from thread_status.integration import Runtime, HOOKS, register
from thread_status.operations import parse_operations
from thread_status.store import Store


def own_echo(mid, name):
    template = update(mid).message
    message = Message(mid, template.date, template.chat,
        from_user=User(99, 'Synthetic bot', True),
        message_thread_id=23, is_topic_message=True,
        forum_topic_edited=ForumTopicEdited(name=name))
    return Update(mid, message=message)


@pytest.mark.asyncio
async def test_own_echo_before_ack_does_not_revoke_business_ownership(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        original = RecordingBot.edit_forum_topic
        async def edit(self, chat_id, message_thread_id, name=None, **kwargs):
            result = await original(self, chat_id, message_thread_id, name=name, **kwargs)
            await rt.observe(own_echo(20, name), None)
            return result
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        await rt.observe(update(), None)
        await admitted(rt)
        assert bot.writes[-1][2] == '[执行中] Business #42'
        assert rt.consumer.peer.business_projection_allowed(TARGET), 'own echo misclassified as external lineage'


@pytest.mark.asyncio
async def test_delayed_own_echo_cannot_rollback_acknowledged_business(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        old_own_name = bot.writes[-1][2]
        await clock.advance(2)
        event = Event(TARGET, 'user_message', 'approved-projection', rt.consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
        await rt.consumer._rename(event, rt.config, prefix, base='Approved business #42', expected=old_own_name)
        assert bot.writes[-1][2] == '[执行中] Approved business #42'
        # This echo belongs to the older successful edit, but neither successful
        # write advances service_versions nor records an outstanding echo identity.
        await rt.observe(own_echo(20, old_own_name), None)
        await settle()
        await clock.advance(2)
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        await clock.advance(2)
        assert bot.writes[-1][2] == '[已暂停] Approved business #42', 'old own echo caused a real rollback write'


@pytest.mark.asyncio
async def test_own_echo_before_ack_preserves_pending_business_proposal(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        original = RecordingBot.edit_forum_topic
        async def edit(self, chat_id, message_thread_id, name=None, **kwargs):
            result = await original(self, chat_id, message_thread_id, name=name, **kwargs)
            await rt.observe(own_echo(30, name), None)
            return result
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        event = Event(TARGET, 'user_message', 'approved-projection', rt.consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
        await rt.consumer._rename(event, rt.config, prefix, base='Approved business #42', expected=bot.writes[-1][2])
        await settle()
        assert rt.consumer.peer.business_projection_allowed(TARGET), 'approved projection echo poisons future title rights'


@pytest.mark.parametrize('global_enabled,telegram_enabled,expected', [(False, False, 0), (False, True, 0), (True, False, 8), (True, True, 16)])
# expected counts the shared lifecycle HOOKS; the Discord runtime additionally owns one pre_gateway_dispatch
# (context normalization). Telegram registers none: topic names never enter the prompt context.
def test_register_wiring_and_discord_global(tmp_path, monkeypatch, global_enabled, telegram_enabled, expected):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    hooks, platforms, middleware, unloads, cli = [], [], [], [], []
    ops = {'enabled': global_enabled, 'telegram': {'enabled': telegram_enabled}}
    cfg = {'operations': ops, 'vocabulary_file': str(Path('examples/discord.yaml').resolve())}
    ctx = SimpleNamespace(get_config=lambda name, default: cfg.get(name, default), llm=object(),
        register_hook=lambda name, cb: hooks.append((name, cb)),
        register_platform_handler=lambda name, cb: platforms.append((name, cb)),
        register_middleware=lambda *args: middleware.append(args),
        register_system_prompt_section=lambda *args, **kwargs: None,
        on_unload=lambda cb: unloads.append(cb), register_cli_command=lambda *args: cli.append(args))
    rt = register(ctx)
    import thread_status.integration as integration
    assert integration.runtime is rt and type(rt) is Runtime
    dispatch = [cb for name, cb in hooks if name == 'pre_gateway_dispatch']
    assert [cb.__self__ for cb in dispatch] == ([rt] if global_enabled else [])
    hooks = [(name, cb) for name, cb in hooks if name != 'pre_gateway_dispatch']
    assert len(hooks) == expected
    assert [name for name, _ in platforms] == ([] if not global_enabled else ['discord', 'telegram'] if telegram_enabled else ['discord'])
    assert len(cli) == 1 and cli[0][0] == 'thread-status'
    if expected == 16:
        assert rt.telegram.home == rt.home == tmp_path
        assert rt.telegram.data_dir == rt.data_dir / 'telegram'
        assert rt.telegram.title_service.home == rt.home
        assert len(middleware) == 1 and middleware[0][1].__self__ is rt
        assert [name for name, _ in hooks[:8]] == list(HOOKS) == [name for name, _ in hooks[8:]]
        for name in ('sessions', 'turns', 'admissions', 'admission_tokens', 'jobs', 'diagnostics'):
            assert getattr(rt, name) is not getattr(rt.telegram, name)


@asynccontextmanager
async def discord_at(tmp_path, cfg):
    from test_consumer_closure import SyntheticDiscord
    from thread_status.closure import Enrollment
    ops = parse_operations({'enabled': True, 'title_updates': True})
    rt = Runtime(cfg, ops, tmp_path / 'plugin_data/status')
    rt.loop = asyncio.get_running_loop()
    rt.store = Store(tmp_path / 'discord.db')
    rt.consumer = Consumer(cfg, SyntheticDiscord(), None, rt.store,
        {'123': Enrollment('123', 'g', 'p', 'task', 'task', True)}, coalesce=0)
    await rt.consumer.start()
    try:
        yield rt
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_two_runtimes_control_filters_and_context_routes(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (tg, bot, clock):
        async with discord_at(tmp_path, tg.config) as dc:
            monkeypatch.setenv('HERMES_HOME', str(tg.home))
            await seed(tg)
            await tg.observe(update(), None)
            await admitted(tg)
            dc.sessions['discord-key'] = '123'
            dc.session_ids['discord-sid'] = '123'
            dg, tgen = dc.consumer.generations['123'], tg.consumer.generations[TARGET]
            # Both observers see every host hook, including foreign-runtime keys.
            for rt in (dc, tg):
                rt.command(platform='telegram', session_key=KEY, command='stop', surface='gateway')
            await settle()
            assert dc.consumer.generations['123'] == dg
            assert tg.consumer.generations[TARGET] > tgen
            tg_before = tg.consumer.generations[TARGET]
            for rt in (dc, tg):
                rt.stopped(platform='discord', session_key='discord-key', invalidation_reason='stop_command')
                rt.reset(platform='discord', old_session_id='discord-sid')
            await settle()
            assert tg.consumer.generations[TARGET] == tg_before
            assert dc.consumer.generations['123'] > dg
            # Re-admit fresh Telegram work and bind a real pinned-host route.
            await tg.observe(update(40), None)
            await admitted(tg, 40)
            class Agent(SimpleNamespace):
                pass
            parent = Agent(session_id='sid', _current_turn_id='turn', _current_task_id='task', _gateway_session_key=KEY)
            with telegram_context(tg.home, parent, message='40'):
                for rt in (dc, tg):
                    rt.beginning(session_id='sid', turn_id='turn', task_id='task')
                await settle()
                for rt in (dc, tg):
                    rt.assistant(session_id='sid', turn_id='turn', task_id='task', assistant_response='Synthetic final')
            await settle()
            await tg.consumer.drain()
            assert ('sid', 'turn') not in dc.turns and tg.turns[('sid', 'turn')][0] == TARGET
            assert dc.diagnostics['native_assistant_message'] == 0
            assert tg.diagnostics['native_assistant_message'] == 1
            assert dc.consumer._rename_policy('123') == (600, 2)
            assert tg.consumer._rename_policy(TARGET) == (1, 1)


@pytest.mark.asyncio
async def test_unknown_name_is_reported_pending_not_polling(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await rt.observe(update(), None)
        await admitted(rt)
        report = rt.report()
        pending = report['renames']['threads'][TARGET]
        assert report['renames']['pending_count'] == 1 and not pending['scheduled']
        assert report['diagnostics']['rename_name_unobserved'] > 0
        assert not bot.writes and not rt.consumer.rename_jobs
        await seed(rt)
        await settle()
        assert bot.writes[-1][2] == '[执行中] Business #42'


@pytest.mark.asyncio
async def test_ptb_observer_error_does_not_stop_either_core_group(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, _):
        rt.native = None
        app = Application.builder().bot(bot).build()
        seen = []
        async def core(update, context):
            seen.append(update.update_id)
        app.add_handler(TypeHandler(Update, core), group=0)
        app.add_handler(TypeHandler(Update, core), group=99)
        rt.factory(app, SimpleNamespace())
        await rt.boot_task
        await app.initialize()
        def broken(*args):
            raise RuntimeError('synthetic observer error')
        monkeypatch.setattr(rt, '_target', broken)
        try:
            await app.process_update(update())
            await settle()
            assert seen == [10, 10]
            assert rt.diagnostics['telegram_observer_failed'] == 1
        finally:
            await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('external', [False, True])
async def test_echo_after_ack_preserves_existing_ownership(tmp_path, external):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        if external:
            await rt.observe(update(2, name='External business'), None)
        await rt.observe(update(), None)
        await admitted(rt)
        peer = rt.consumer.peer
        known = peer.names[TARGET]
        await rt.observe(own_echo(20, bot.writes[-1][2]), None)
        await settle()
        assert peer.names[TARGET] is known
        assert peer.business_projection_allowed(TARGET) is not external
        assert not peer.awaiting_name(TARGET)
        assert len(bot.writes) == 1


@pytest.mark.asyncio
async def test_early_echo_keeps_exact_approved_proposal(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        original = RecordingBot.edit_forum_topic
        async def edit(self, chat_id, message_thread_id, name=None, **kwargs):
            pending = rt.consumer.rename_pending[TARGET]
            assert pending.base == 'Approved business #42'
            attempt = rt.consumer.peer.attempts[TARGET][-1]
            assert attempt.name == name and not attempt.acknowledged and not attempt.finished
            result = await original(self, chat_id, message_thread_id, name=name, **kwargs)
            await rt.observe(own_echo(20, name), None)
            assert rt.consumer.rename_pending[TARGET] is pending
            return result
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        event = Event(TARGET, 'user_message', 'approved', rt.consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
        await rt.consumer._rename(event, rt.config, prefix, base='Approved business #42', expected=bot.writes[-1][2])
        assert (await rt.consumer.peer.get_thread(TARGET)).name == '[执行中] Approved business #42'
        assert rt.store.business_matches(TARGET, 'Approved business #42')
        assert not rt.consumer.rename_pending


@pytest.mark.asyncio
@pytest.mark.parametrize('order', [(0, 1, 2), (2, 0, 1), (1, 2, 0)])
async def test_multiple_acknowledged_writes_before_any_echo(tmp_path, order):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        prefix = next(p for p in rt.config.prefixes if p.display == '[执行中]')
        for base in ('Approved second #42', 'Approved third #42'):
            await clock.advance(2)
            event = Event(TARGET, 'user_message', base, rt.consumer.generations[TARGET], '')
            await rt.consumer._rename(event, rt.config, prefix, base=base, expected=bot.writes[-1][2])
        names = [write[2] for write in bot.writes]
        peer = rt.consumer.peer
        known = peer.names[TARGET]
        for mid, index in enumerate(order, 30):
            await rt.observe(own_echo(mid, names[index]), None)
            assert peer.names[TARGET] is known
            assert peer.business_projection_allowed(TARGET)
        assert [attempt.sequence for attempt in peer.attempts[TARGET]] == [1, 2, 3]
        assert all(attempt.acknowledged for attempt in peer.attempts[TARGET])
        await clock.advance(2)
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        await clock.advance(2)
        assert bot.writes[-1][2] == '[已暂停] Approved third #42'


@pytest.mark.asyncio
@pytest.mark.parametrize('other_bot', [False, True])
async def test_other_actor_matching_an_old_attempt_is_external(tmp_path, other_bot):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        old_name = bot.writes[-1][2]
        await clock.advance(2)
        peer = rt.consumer.peer
        await peer.rename(TARGET, '[执行中] New approved business')
        # Same string as a recorded attempt, but actor 42 is NOT this bot (99).
        await rt.observe(update(20, name=old_name, bot=other_bot), None)
        assert not peer.business_projection_allowed(TARGET)
        assert not peer.awaiting_name(TARGET)
        assert (await peer.get_thread(TARGET)).name == old_name
        await settle()
        await clock.advance(2)
        assert peer.names[TARGET].external


@pytest.mark.asyncio
async def test_unknown_own_actor_parks_stop_until_external_name_arrives(tmp_path):
    from thread_status.telegram_peer import UnknownTopicName
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await rt.observe(own_echo(20, 'Hermes-native same-bot edit'), None)
        peer = rt.consumer.peer
        assert peer.awaiting_name(TARGET)
        assert not peer.business_projection_allowed(TARGET)
        with pytest.raises(UnknownTopicName, match='own_echo_unknown'):
            await peer.get_thread(TARGET)
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        await clock.advance(2)
        pending = rt.report()['renames']['threads'][TARGET]
        assert pending['awaiting_name'] and pending['uncertain_reason'] == 'own_echo_unknown'
        assert rt.report()['renames']['pending_count'] == 1
        assert not pending['scheduled'] and not rt.consumer.rename_jobs
        assert len(bot.writes) == 1
        # Even a known old echo cannot resolve uncertainty.
        await rt.observe(own_echo(21, bot.writes[0][2]), None)
        assert peer.awaiting_name(TARGET)
        await rt.observe(update(22, name='Fresh external business'), None)
        await settle()
        assert bot.writes[-1][2] == '[已暂停] Fresh external business'
        assert not peer.awaiting_name(TARGET) and peer.names[TARGET].external


@pytest.mark.asyncio
async def test_repeated_name_attempts_are_ambiguous(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        peer = rt.consumer.peer
        for name in ('[run] A', '[run] B', '[run] A'):
            await peer.rename(TARGET, name)
        await rt.observe(own_echo(20, '[run] A'), None)
        assert peer.awaiting_name(TARGET)
        assert peer.uncertain_reason(TARGET) == 'own_echo_ambiguous'
        assert peer.names[TARGET].name == '[run] A'


@pytest.mark.asyncio
async def test_attempt_window_is_bounded_and_evicted_echo_parks(tmp_path):
    from thread_status.telegram_peer import RECENT_ATTEMPTS
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        peer = rt.consumer.peer
        for index in range(RECENT_ATTEMPTS + 2):
            await peer.rename(TARGET, f'[run] Business {index}')
        assert len(peer.attempts[TARGET]) == RECENT_ATTEMPTS
        assert peer.attempts[TARGET][0].sequence == 3
        await rt.observe(own_echo(20, '[run] Business 0'), None)
        assert peer.awaiting_name(TARGET)
        assert peer.uncertain_reason(TARGET) == 'own_echo_unknown'
        assert peer.names[TARGET].name == f'[run] Business {RECENT_ATTEMPTS + 1}'


@pytest.mark.asyncio
@pytest.mark.parametrize('early', [False, True])
async def test_unacknowledged_echo_is_not_a_business_baseline(tmp_path, monkeypatch, early):
    from telegram.error import TimedOut
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        peer = rt.consumer.peer
        async def edit(self, *args, **kwargs):
            if early:
                await rt.observe(own_echo(20, kwargs['name']), None)
            raise TimedOut()
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        with pytest.raises(TimedOut):
            await peer.rename(TARGET, '[run] Possibly applied')
        if not early:
            await rt.observe(own_echo(20, '[run] Possibly applied'), None)
        assert peer.awaiting_name(TARGET)
        assert peer.names[TARGET].name == 'Business #42'
        assert not peer.attempts[TARGET][-1].acknowledged


@pytest.mark.asyncio
@pytest.mark.parametrize('uncertain', [False, True])
async def test_concurrent_observation_fences_ack_and_later_echo(tmp_path, monkeypatch, uncertain):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        peer = rt.consumer.peer
        async def edit(self, *args, **kwargs):
            await rt.observe(own_echo(20, kwargs['name']), None)
            if uncertain:
                await rt.observe(own_echo(21, 'Unknown native business'), None)
            else:
                await rt.observe(update(21, name='Concurrent external business'), None)
            return True
        monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
        await peer.rename(TARGET, '[run] Old business')
        if uncertain:
            assert peer.awaiting_name(TARGET)
            assert peer.names[TARGET].name == 'Business #42'
        else:
            assert (await peer.get_thread(TARGET)).name == 'Concurrent external business'
            assert peer.names[TARGET].external
        await rt.observe(own_echo(22, '[run] Old business'), None)
        assert peer.awaiting_name(TARGET)
        assert peer.uncertain_reason(TARGET) == 'own_echo_order_uncertain'


@pytest.mark.asyncio
async def test_uninitialized_bot_identity_does_not_attribute_by_is_bot(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        # Real PTB id property raises until the Application caches get_me.
        bot._bot_user = None
        await rt.observe(own_echo(20, 'Unverifiable bot edit'), None)
        assert rt.consumer.peer.awaiting_name(TARGET)
        assert rt.consumer.peer.uncertain_reason(TARGET) == 'bot_identity_unavailable'
        assert rt.diagnostics['telegram_observer_failed'] == 0


@pytest.mark.asyncio
async def test_echo_cannot_match_another_targets_attempt(tmp_path):
    from thread_status.telegram_scope import target_key
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        peer = rt.consumer.peer
        other = target_key('-1001234567890', '24')
        peer.observe_name(other, 'Other business', created=True)
        await peer.rename(other, '[run] Other business')
        await rt.observe(own_echo(20, '[run] Other business'), None)
        assert peer.awaiting_name(TARGET)
        assert not peer.awaiting_name(other)


@pytest.mark.asyncio
async def test_target_and_uncertainty_eviction_cannot_restore_stale_name(tmp_path):
    from thread_status.telegram_scope import target_key
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        peer = rt.consumer.peer
        await peer.rename(TARGET, '[run] Business #42')
        await rt.observe(own_echo(20, 'Unknown own edit'), None)
        for topic in range(100, 1124):
            target = target_key('-1001234567890', str(topic))
            peer.observe_name(target, 'Business', actor=User(99, 'Synthetic bot', True))
        assert len(peer.uncertain) == 1024
        assert TARGET not in peer.names and TARGET not in peer.attempts
        assert peer.awaiting_name(TARGET)
        assert peer.uncertain_reason(TARGET) == 'name_unobserved'


@pytest.mark.asyncio
async def test_missing_name_report_explains_parking(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await rt.observe(update(), None)
        await admitted(rt)
        pending = rt.rename_report()['threads'][TARGET]
        assert pending['awaiting_name'] and pending['uncertain_reason'] == 'name_unobserved'
        assert not pending['scheduled']
