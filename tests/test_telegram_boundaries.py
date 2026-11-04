"""Additional race/host contracts. Real pinned host and PTB, synthetic transports only."""
import asyncio
from contextlib import contextmanager
from copy import deepcopy

from types import SimpleNamespace
import os

import pytest

from test_telegram import CHAT, TARGET, KEY, RecordingBot, admitted, runtime_at, seed, update
from rename_clock import settle
from thread_status.context_hooks import task_route
from thread_status.engine import Event


@pytest.mark.asyncio
async def test_late_observer_joins_exact_admission(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        await admitted(rt)
        assert not bot.writes and not rt.scopes
        await rt.observe(update(), None)
        await settle()
        assert bot.writes[-1][2] == '[执行中] Business #42'
        assert not rt.waiting


@pytest.mark.asyncio
async def test_pending_latest_wins_over_stop_before_budget_reopens(tmp_path):
    from thread_status.config import parse
    cfg = parse({'triggers': {'user_message': True}, 'prefixes': [
        {'display': '[run]', 'description': 'run', 'triggers': {'user_message': 'direct'}},
        {'display': '[pause]', 'description': 'pause', 'triggers': {'command_list': ['/stop']}}]})
    async with runtime_at(tmp_path, config=cfg) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        assert rt.consumer.rename_pending[TARGET].prefix.display == '[pause]'
        await rt.observe(update(20), None)
        await admitted(rt, 20)
        await clock.advance(2)
        assert bot.writes == [(int(CHAT), 23, '[run] Business #42')]
        assert not rt.consumer.rename_pending


@pytest.mark.asyncio
async def test_repeated_forbidden_opens_circuit_and_probe_recovers(tmp_path):
    from telegram.error import Forbidden
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        bot.failure = Forbidden('rights missing')
        await rt.observe(update(), None)
        await admitted(rt)
        for _ in range(2):
            bot.failure = Forbidden('rights missing')
            await clock.advance(rt.consumer._rename_due(TARGET) - clock())
        assert rt.consumer.rename_report()['threads'][TARGET]['blocked']
        assert len(bot.writes) == 3
        await clock.advance(rt.consumer._rename_due(TARGET) - clock())
        assert len(bot.writes) == 4 and not rt.consumer.rename_pending
        assert rt.consumer.diagnostics['rename_circuit_closed'] == 1


@pytest.mark.asyncio
async def test_retry_after_timedelta_property(tmp_path, monkeypatch):
    from telegram.error import RetryAfter
    from datetime import timedelta
    monkeypatch.setenv('PTB_TIMEDELTA', '1')
    error = RetryAfter(timedelta(seconds=777))
    assert isinstance(error.retry_after, timedelta)
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        bot.failure = error
        await rt.observe(update(), None)
        await admitted(rt)
        assert rt.consumer._rename_due(TARGET) == clock() + 777


@pytest.mark.asyncio
async def test_long_business_name_not_truncated_for_prefix(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        business = '业务' * 63 + '#7'
        await seed(rt, business)
        await rt.observe(update(), None)
        await admitted(rt)
        assert not bot.writes
        assert (await rt.consumer.peer.get_thread(TARGET)).name == business


@pytest.mark.asyncio
async def test_external_name_during_inflight_write_survives_ack(tmp_path, monkeypatch):
    from thread_status.telegram_peer import TelegramPeer
    bot = RecordingBot()
    peer = TelegramPeer(bot)
    peer.observe_name(TARGET, 'Old business', created=True)
    entered, release = asyncio.Event(), asyncio.Event()
    async def edit(self, *args, **kwargs):
        entered.set()
        await release.wait()
        return True
    monkeypatch.setattr(RecordingBot, 'edit_forum_topic', edit)
    write = asyncio.create_task(peer.rename(TARGET, '[run] Old business'))
    await entered.wait()
    peer.observe_name(TARGET, 'Native new business')
    release.set()
    await write
    assert (await peer.get_thread(TARGET)).name == 'Native new business'


@pytest.mark.asyncio
async def test_old_service_update_cannot_revert_newer_external_name(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        await rt.observe(update(40, name='New native name'), None)
        await rt.observe(update(30, name='Delayed old name'), None)
        assert (await rt.consumer.peer.get_thread(TARGET)).name == 'New native name'


def test_recording_bot_mirrors_real_22_8_parameter_kinds_and_defaults():
    from inspect import signature
    from telegram import Bot, __version__
    assert __version__ == '22.8'
    real = signature(Bot.edit_forum_topic).parameters
    fake = signature(RecordingBot.edit_forum_topic).parameters
    assert tuple(fake) == tuple(real)
    assert [(p.kind, p.default) for p in fake.values()] == [(p.kind, p.default) for p in real.values()]


@pytest.mark.asyncio
@pytest.mark.parametrize('command', ['go', 'stop'])
async def test_command_first_dynamic_enrollment_and_idle_stop(tmp_path, monkeypatch, command):
    from thread_status.config import parse
    cfg = parse({'prefixes': [{'display': '[go]', 'description': 'literal',
                              'triggers': {'command_list': ['/go', '/stop']}}]})
    async with runtime_at(tmp_path, config=cfg) as (rt, bot, _):
        monkeypatch.setenv('HERMES_HOME', str(rt.home))
        await seed(rt)
        await rt.observe(update(text='/' + command), None)
        rt.command(platform='telegram', session_key=KEY, command=command, args_raw='', surface='gateway')
        await settle()
        assert TARGET in rt.scopes
        if command == 'stop':
            assert not bot.writes  # idle pre-command never authorizes the stop effect
        else:
            assert bot.writes == [(int(CHAT), 23, '[go] Business #42')]


@contextmanager
def telegram_context(home, agent, *, chat=CHAT, topic='23', chat_type='group', message='10', raw_id='sid'):
    from gateway.run import GatewayRunner
    from gateway.session import SessionContext, SessionSource
    from gateway.config import Platform
    from gateway.session_context import clear_session_vars, set_current_session_id
    from agent.subagent_lifecycle import bind_subagent_parent
    source = SessionSource(platform=Platform.TELEGRAM, chat_id=chat, thread_id=topic,
                           chat_type=chat_type, user_id='42', message_id=message)
    context = SessionContext(source, [Platform.TELEGRAM], {}, session_key=agent._gateway_session_key)
    tokens = GatewayRunner._set_session_env(SimpleNamespace(adapters={}), context)
    set_current_session_id(raw_id)
    try:
        with bind_subagent_parent(agent):
            yield source
    finally:
        clear_session_vars(tokens)


@pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
@pytest.mark.asyncio
async def test_real_contextvars_bind_tail_and_reject_dm_general_wrong_platform(tmp_path, monkeypatch):
    class Agent(SimpleNamespace):
        pass
    async with runtime_at(tmp_path) as (rt, bot, _):
        monkeypatch.setenv('HERMES_HOME', str(rt.home))
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        parent = Agent(session_id='sid', _current_turn_id='turn', _current_task_id='task', _gateway_session_key=KEY)
        with telegram_context(rt.home, parent, raw_id=''):
            route = task_route(rt.home, 'sid', 'turn', 'task')
            assert route[0]['THREAD_ID'] == TARGET and route[0]['SCOPE_ID'] == CHAT
            rt.beginning(session_id='sid', turn_id='turn', task_id='task')
            await settle()
            rt.tool(session_id='sid', turn_id='turn', task_id='task', tool_call_id='tool', result='Synthetic result')
            rt.assistant(session_id='sid', turn_id='turn', task_id='task', assistant_response='Synthetic final')
            rt.assistant(session_id='sid', turn_id='turn', task_id='task', assistant_response='Synthetic final')
        await settle()
        await rt.consumer.drain()
        assert rt.turns[('sid', 'turn')][0] == TARGET
        assert rt.diagnostics['native_tool_message'] == 1
        assert rt.consumer.diagnostics['duplicate'] == 1
        for options in ({'topic': '1'}, {'chat': '42', 'chat_type': 'dm'}, {'chat_type': 'thread'}, {'chat': '-01'}):
            with telegram_context(rt.home, parent, **options):
                assert task_route(rt.home, 'sid', 'turn', 'task') is None


# Reuse the real AIAgent + recording HTTP fixture, never a provider socket.
import test_cache_parity_fork
live = test_cache_parity_fork.live


@pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
@pytest.mark.asyncio
async def test_telegram_real_cache_parity_fork_generation(live):
    parent, titles, captured, _, _, _ = live
    before = deepcopy(parent._session_messages)
    with telegram_context(titles.home, parent):
        route = task_route(titles.home, 'sid', 'turn', 'task')
        assert route and route[0]['THREAD_ID'] == TARGET
        generated = await titles.generate('sid', titles.snapshot('sid'),
                                         {'base_title': 'Business [42]', 'events': []}, route[1])
    assert generated == 'Business [42] new topic'
    assert len(captured) == 1
    request = captured[0][1]
    assert request['messages'][0]['content'] == parent._cached_system_prompt
    assert request['messages'][1:-1] == before
    assert request['prompt_cache_key'] == 'synthetic-parent-explicit-cache-scope'
    assert parent._session_messages == before


@pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
@pytest.mark.asyncio
async def test_external_native_rename_never_reacquires_business_title(tmp_path):
    from thread_status.jev import Decision
    class Judge:
        async def decide(self, config, candidates, state):
            return Decision('s0', False, False, rename=True)
        async def aclose(self):
            pass
    class Titles:
        def snapshot(self, session):
            return 'Native business'
        async def generate(self, *args):
            raise AssertionError('external business must not be rewritten')
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await rt.observe(update(20, name='Native business', bot=True), None)
        rt.consumer.titles = Titles()
        rt.consumer.jev = Judge()
        rt.store.project_business(TARGET, 'Native business')
        rt.consumer.submit(Event(TARGET, 'assistant_message', 'final', rt.consumer.generations[TARGET],
                                 'Synthetic final', session_id='sid', turn_id='turn'))
        await rt.consumer.drain()
        assert rt.consumer.diagnostics['projection_business_unowned'] == 1
        assert rt.consumer.diagnostics['title_generation_failed'] == 0


import test_host_native
native = test_host_native.native


@pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
@pytest.mark.asyncio
async def test_real_plugin_registry_adapter_hoisting_and_prompt_source(native):
    from gateway.config import PlatformConfig, Platform
    from gateway.platforms.base import MessageType
    from gateway.session import SessionContext, build_session_context_prompt
    from hermes_cli.plugins import PluginContext
    from plugins.platforms.telegram.adapter import TelegramAdapter
    from telegram import Update
    from telegram.ext import Application, TypeHandler
    from thread_status.operations import parse_operations
    from thread_status.telegram_runtime import register_telegram
    manager, discord_rt, home = native
    assert not manager.get_platform_handler_factories('telegram')  # Default-off is zero wiring.
    ctx = PluginContext(manager._plugins['discord-thread-status'].manifest, manager)
    ops = parse_operations({'enabled': True, 'title_updates': True,
                            'telegram': {'enabled': True, 'enroll_chats': [CHAT]}})
    rt = register_telegram(ctx, discord_rt.config, ops, discord_rt.data_dir / 'telegram')
    adapter = TelegramAdapter(PlatformConfig(enabled=True, extra={}))
    bot = RecordingBot()
    app = Application.builder().bot(bot).build()
    core_calls = []
    async def core(update, context):
        core_calls.append(update.update_id)
    catchall, platform_catchall = TypeHandler(Update, core), TypeHandler(Update, core)
    app.add_handler(catchall, group=0)
    app.add_handler(platform_catchall, group=99)
    adapter._core_handler_ids = {id(catchall), id(platform_catchall)}
    adapter._wire_plugin_handlers(app)  # Real host late-wire hoisting, no fake ctx/adapter method.
    await rt.boot_task
    assert rt.consumer is not None and not rt.consumer.scopes
    assert rt.home == home
    assert rt.consumer.closure.enabled is False
    assert app.handlers[0] == [catchall] and app.handlers[99] == [platform_catchall]
    assert app.handlers[rt.handler_group] == [rt.handler]
    await app.initialize()
    try:
        await app.process_update(update())
        await settle()
        assert core_calls == [10, 10] and (TARGET, '10') in rt.observed
        message = update(20, name='STATUS-ONLY-LIVE-TOPIC', created=True).message
        event = adapter._build_message_event(message, MessageType.TEXT)
        assert event.source.chat_name == 'Group title'
        assert event.source.chat_topic is None
        assert event.source.thread_id == '23' and event.source.chat_type == 'group'
        prompt = build_session_context_prompt(SessionContext(event.source, [Platform.TELEGRAM], {}, session_key=KEY))
        assert 'STATUS-ONLY-LIVE-TOPIC' not in prompt and 'Group title' in prompt
        adapter.config.extra['group_topics'] = {CHAT: [{'thread_id': 23, 'name': 'Config binding'}]}
        bound = adapter._build_message_event(message, MessageType.TEXT)
        assert bound.source.chat_topic == 'Config binding'
        assert bound.source.chat_name == 'Group title'
    finally:
        await rt.aclose()
        await app.shutdown()
    assert rt.handler_group not in app.handlers
