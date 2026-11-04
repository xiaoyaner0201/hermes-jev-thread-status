"""PTB 22.8 objects + recording Bot; no Telegram/provider transport."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from telegram import Chat, ForumTopicCreated, ForumTopicEdited, Message, Update, User
from telegram.error import BadRequest, Forbidden, RetryAfter, TimedOut
from telegram.ext import Application, ExtBot, TypeHandler
from telegram._utils.defaultvalue import DEFAULT_NONE

from rename_clock import Clock, settle
from thread_status.config import ConfigError, load, parse
from thread_status.engine import Consumer, Event
from thread_status.operations import parse_operations
from thread_status.store import Store


CHAT = '-1001234567890'
TARGET = f'telegram:{CHAT}:23'
KEY = f'agent:main:telegram:group:{CHAT}:23'
SOURCE = {'chat_id': CHAT, 'thread_id': '23', 'chat_type': 'group', 'user_id': '42'}


class RecordingBot(ExtBot):
    """Mirrors Bot.edit_forum_topic's full 22.8 call shape, including timeout kwargs."""
    __slots__ = ('writes', 'failure')

    def __setattr__(self, name, value):
        if name in ('writes', 'failure'):
            object.__setattr__(self, name, value)
        else:
            super().__setattr__(name, value)

    def __init__(self):
        super().__init__('123:SYNTHETIC-NOT-A-CREDENTIAL')
        self.writes = []
        self.failure = None

    async def initialize(self):
        self._bot_user = User(99, 'Synthetic bot', True)

    async def shutdown(self):
        pass

    async def edit_forum_topic(self, chat_id, message_thread_id, name=None, icon_custom_emoji_id=None,
                              *, read_timeout=DEFAULT_NONE, write_timeout=DEFAULT_NONE,
                              connect_timeout=DEFAULT_NONE, pool_timeout=DEFAULT_NONE, api_kwargs=None):
        self.writes.append((chat_id, message_thread_id, name))
        if self.failure:
            error, self.failure = self.failure, None
            raise error
        return True


def update(mid=10, *, text='Synthetic task', bot=False, name=None, created=False,
           chat=CHAT, thread=23, forum=True, private=False, edited=False):
    service = ({'forum_topic_created': ForumTopicCreated(name, 0)} if created else
               {'forum_topic_edited': ForumTopicEdited(name)}) if name is not None else {}
    message = Message(mid, datetime(2026, 1, 1, tzinfo=timezone.utc),
                      Chat(int(chat), 'private' if private else 'supergroup', title='Group title', is_forum=forum),
                      from_user=User(42, 'Synthetic human', bot), text=None if service else text,
                      message_thread_id=thread, is_topic_message=thread is not None, **service)
    return Update(mid, **{'edited_message' if edited else 'message': message})


@asynccontextmanager
async def runtime_at(tmp_path, *, config=None, policy=None):
    from thread_status.telegram_peer import TelegramPeer
    from thread_status.telegram_runtime import TelegramRuntime
    cfg = config or load('examples/discord.yaml')
    ops = parse_operations({'enabled': True, 'title_updates': True,
                            'telegram': {'enabled': True, 'enroll_chats': [CHAT], **(policy or {})}})
    rt = TelegramRuntime(cfg, ops, tmp_path / 'plugin_data/status/telegram')
    bot, clock = RecordingBot(), Clock()
    await bot.initialize()  # Synthetic cached identity, like PTB Application.initialize.
    rt.native = SimpleNamespace(bot=bot)
    rt.loop = asyncio.get_running_loop()
    rt.store = Store(tmp_path / 'state.db')
    rt.consumer = Consumer(cfg, TelegramPeer(bot), None, rt.store, {}, coalesce=0,
                           clock=clock, sleep=clock.sleep)
    await rt.consumer.start()
    try:
        yield rt, bot, clock
    finally:
        await rt.aclose()


async def admitted(rt, mid=10, text='Synthetic task', source=None):
    rt.admitted(platform='telegram', source=SOURCE if source is None else source,
                session_key=KEY, message_id=str(mid), text=text)
    await settle()
    await rt.consumer.drain()


async def seed(rt, name='Business #42'):
    await rt.observe(update(1, name=name, created=True), None)


def test_config_defaults_and_literal_validation():
    assert not parse_operations({}).telegram.enabled
    for value in (123, True, '100123', '-0', '-01', '－123', '-１２３', '-1x'):
        with pytest.raises(ConfigError):
            parse_operations({'telegram': {'enabled': True, 'enroll_chats': [value]}})
    for raw in ({'enroll_chats': [CHAT, CHAT]}, {'exclude_topics': ['23']},
                {'enabled': 1}, {'unknown': True}):
        with pytest.raises(ConfigError):
            parse_operations({'telegram': raw})


@pytest.mark.asyncio
async def test_human_direct_and_bot_ignored(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        assert bot.writes == [(int(CHAT), 23, '[执行中] Business #42')]
        assert TARGET in rt.scopes and '23' not in rt.scopes
        generation = rt.consumer.generations[TARGET]
        await rt.observe(update(11, bot=True), None)
        await admitted(rt, 11)
        assert rt.consumer.generations[TARGET] == generation
        assert len(bot.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['disabled', 'deny', 'exclude', 'general', 'missing', 'dm', 'not_forum'])
async def test_enrollment_denied(tmp_path, case):
    policy = {'disabled': {'enabled': False}, 'deny': {'enroll_chats': []},
              'exclude': {'exclude_topics': [TARGET]}}.get(case, {})
    options = {'general': {'thread': 1}, 'missing': {'thread': None},
               'dm': {'private': True, 'chat': '42'}, 'not_forum': {'forum': False}}.get(case, {})
    async with runtime_at(tmp_path, policy=policy) as (rt, bot, _):
        await rt.observe(update(1, name='Business', created=True, **options), None)
        await rt.observe(update(**options), None)
        await admitted(rt)
        assert not rt.scopes and not bot.writes
        if case == 'disabled':
            assert not rt.consumer.peer.names


@pytest.mark.asyncio
async def test_unknown_name_waits_then_service_seeds_pending_status(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await rt.observe(update(), None)
        await admitted(rt)
        assert not bot.writes
        await seed(rt)
        await settle()
        assert bot.writes[-1][2] == '[执行中] Business #42'


@pytest.mark.asyncio
async def test_service_names_native_rename_and_icon_only(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await rt.observe(update(12, name='Native business title', bot=True), None)
        await clock.advance(2)
        assert bot.writes[-1][2] == '[执行中] Native business title'
        view = await rt.consumer.peer.get_thread(TARGET)
        icon = Message(13, datetime(2026, 1, 1, tzinfo=timezone.utc),
                       Chat(int(CHAT), 'supergroup', is_forum=True),
                       forum_topic_edited=ForumTopicEdited(icon_custom_emoji_id='123'), message_thread_id=23)
        await rt.observe(Update(13, message=icon), None)
        assert (await rt.consumer.peer.get_thread(TARGET)).name == view.name
        assert not rt.store.business_matches(TARGET, 'Native business title')


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [BadRequest('Topic_not_modified'), BadRequest('TOPIC_NOT_MODIFIED')])
async def test_not_modified_counts_as_confirmed_equal(tmp_path, error):
    async with runtime_at(tmp_path) as (rt, bot, _):
        await seed(rt)
        bot.failure = error
        await rt.observe(update(), None)
        await admitted(rt)
        assert (await rt.consumer.peer.get_thread(TARGET)).name == '[执行中] Business #42'
        assert not rt.consumer.rename_pending
        assert not rt.consumer.rename_failures


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [RetryAfter(180), RetryAfter(timedelta(seconds=181)),
                                       Forbidden('not enough rights'), TimedOut(), BadRequest('Topic not found')])
async def test_errors_backoff_without_false_confirmation(tmp_path, error):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        bot.failure = error
        await rt.observe(update(), None)
        await admitted(rt)
        assert (await rt.consumer.peer.get_thread(TARGET)).name == 'Business #42'
        assert TARGET in rt.consumer.rename_pending
        due = rt.consumer._rename_due(TARGET)
        retry = getattr(error, 'retry_after', 0)
        retry = retry.total_seconds() if isinstance(retry, timedelta) else retry
        assert due >= clock() + max(1, retry)
        await clock.advance(due - clock())
        assert bot.writes[-1][2] == '[执行中] Business #42'
        assert not rt.consumer.rename_pending


@pytest.mark.asyncio
async def test_latest_wins_stop_and_no_discord_ten_minute_budget(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        rt.command(platform='telegram', session_key=KEY, command='stop', surface='gateway')
        await settle()
        assert len(bot.writes) == 1  # pre-command/idle stop is not an effect
        rt.stopped(platform='telegram', session_key=KEY, invalidation_reason='stop_command')
        await settle()
        await clock.advance(2)
        assert bot.writes[-1][2] == '[已暂停] Business #42'
        await rt.observe(update(20), None)
        await admitted(rt, 20)
        await clock.advance(2)
        assert bot.writes[-1][2] == '[执行中] Business #42'
        assert len(bot.writes) == 3
        assert not rt.consumer.rename_pending


@pytest.mark.asyncio
async def test_command_list_literal_and_empty_arguments(tmp_path):
    cfg = parse({'prefixes': [{'display': '[literal]', 'description': 'literal command',
                              'triggers': {'command_list': ['/go arg', '/bare']}}]})
    async with runtime_at(tmp_path, config=cfg) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        rt.command(platform='telegram', session_key=KEY, command='go', args_raw='arg', surface='gateway')
        await settle()
        assert bot.writes[-1][2] == '[literal] Business #42'
        await clock.advance(2)
        rt.command(platform='telegram', session_key=KEY, command='bare', args_raw='', surface='gateway')
        await settle()
        assert len(bot.writes) == 1  # equality, no extra write


@pytest.mark.asyncio
async def test_real_ptb_groups_observer_never_consumes_core(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, _):
        rt.native = None
        app = Application.builder().bot(bot).build()
        seen = []
        async def core(update, context):
            seen.append(update.update_id)
        app.add_handler(TypeHandler(Update, core), group=0)
        rt.factory(app, SimpleNamespace())
        await rt.boot_task
        await app.initialize()
        try:
            assert rt.handler.block is False
            assert rt.handler_group != 0 and rt.handler_group != 99
            await app.process_update(update())
            await settle()
            assert seen == [10]
            assert (TARGET, '10') in rt.observed
        finally:
            await app.shutdown()


@pytest.mark.asyncio
async def test_telegram_tail_dedup_uses_same_engine(tmp_path):
    from thread_status.jev import Decision
    class Judge:
        def __init__(self):
            self.calls = []
        async def decide(self, config, candidates, state):
            self.calls.append(state)
            return Decision('s0', False, False)
        async def aclose(self):
            pass
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        judge = rt.consumer.jev = Judge()
        event = Event(TARGET, 'assistant_message', 'a', rt.consumer.generations[TARGET],
                      'Synthetic final', phase='final', session_id='sid', turn_id='turn')
        assert rt.consumer.submit(event)
        assert not rt.consumer.submit(event)
        await rt.consumer.drain()
        assert len(judge.calls) == 1
        assert rt.consumer.diagnostics['duplicate'] == 1
        await clock.advance(2)
        assert not rt.store.candidates()
