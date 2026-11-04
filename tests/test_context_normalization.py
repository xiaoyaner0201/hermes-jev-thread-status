"""Pre-context normalization against the pinned host, without network or SQLite."""
import asyncio
from dataclasses import asdict, replace
import os
from pathlib import Path
from types import SimpleNamespace
import weakref

import pytest

from thread_status.config import load
from thread_status.integration import Runtime
from thread_status.operations import parse_operations

HOST = os.getenv('HERMES_SOURCE')
pytestmark = pytest.mark.skipif(not HOST, reason='explicit frozen host required')
ROOT = Path(__file__).resolve().parents[1]


def test_normalize_context_config_default_and_independence():
    assert parse_operations({}).normalize_context is False
    assert parse_operations({'normalize_context': True}).normalize_metadata is False
    assert parse_operations({'normalize_metadata': True}).normalize_context is False
    for value in (0, 1, None, 'true', [], {}):
        with pytest.raises(ValueError):
            parse_operations({'normalize_context': value})
    import yaml
    assert parse_operations(yaml.safe_load((ROOT / 'examples/operations.yaml').read_text())).normalize_context is False


@pytest.fixture
def rig(tmp_path, monkeypatch):
    import discord
    from discord.ext import commands
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource
    from gateway.run import GatewayRunner
    monkeypatch.setattr('gateway.session._discord_tools_loaded', lambda: True)
    from plugins.platforms.discord.adapter_thread_titles import DiscordThreadTitlesMixin, SemanticThreadRenames
    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    guild = discord.Guild(state=bot._connection, data={
        'id': '456', 'name': '[执行中] Guild', 'owner_id': '42',
        'roles': [], 'channels': [{'id': '789', 'type': 0, 'name': '[需反馈] parent', 'position': 0}],
        'threads': [{'id': '123', 'parent_id': '789', 'type': 11,
                     'name': '[执行中] [EP01] Foo / #123', 'owner_id': '42',
                     'message_count': 0, 'member_count': 0,
                     'thread_metadata': {'archived': False, 'auto_archive_duration': 1440,
                                         'archive_timestamp': '2026-01-01T00:00:00+00:00',
                                         'locked': False}}]})
    bot._connection._guilds[guild.id] = guild
    thread = bot.get_channel(123)
    assert isinstance(thread, discord.Thread)
    operations = parse_operations({'enabled': True, 'normalize_context': True,
        'enrollments': [{'thread_id': '123', 'guild_id': '456', 'parent_id': '789',
                         'task_id': 'task', 'kind': 'task'}]})
    runtime = Runtime(load(ROOT / 'examples/discord.yaml'), operations, tmp_path / 'data')
    runtime.native = bot
    # Any accidental database/report/network use fails; only the SDK cache is available.
    class Forbidden:
        def __getattr__(self, key):
            raise AssertionError('hook must not access SQLite')
    runtime.store = Forbidden()
    runner = object.__new__(GatewayRunner)
    runner.adapters = {}
    formatter = SimpleNamespace(_semantic_thread_renames=SemanticThreadRenames(),
                                _is_forum_parent=lambda parent: isinstance(parent, discord.ForumChannel))
    def event(name=None, **changes):
        if name is not None:
            thread.name = name
        source = SessionSource(platform=Platform.DISCORD, chat_id='123', thread_id='123',
            chat_type='thread', scope_id='456', parent_chat_id='789', user_id='42',
            user_name='human', message_id='10', chat_topic='topic',
            chat_name=DiscordThreadTitlesMixin._format_thread_chat_name(formatter, thread),
            auto_thread_created=True, auto_thread_initial_name='opening words')
        source = replace(source, **changes)
        source._transport_adapter_ref = weakref.ref(bot)
        source._authorization_profile_home = tmp_path
        source._identity = object()
        source._trusted_sender_evidence = object()
        return MessageEvent(text='/help [执行中] literal user text', source=source, message_id='10')
    return SimpleNamespace(runtime=runtime, bot=bot, thread=thread, guild=guild, runner=runner,
                           event=event, formatter=formatter)


def context(event):
    from gateway.config import Platform
    from gateway.session import SessionContext
    return SessionContext(source=event.source, connected_platforms=[Platform.DISCORD], home_channels={})


@pytest.mark.asyncio
async def test_foreign_channel_vocabulary_grants_no_removal(rig):
    from thread_status.config import parse
    rig.runtime.config = parse({'channels': [{'parents': ['888'], 'prefixes': [
        {'display': '[长期跟踪]', 'description': 'track'}]}]})
    event = rig.event('[长期跟踪] [business] Foo')
    original = event.source
    await rig.runtime.pre_gateway_dispatch(event=event)
    assert event.source is original
    assert event.source.chat_name.endswith(' / [长期跟踪] [business] Foo')
    event = rig.event('[unowned] Foo')
    original = event.source
    await rig.runtime.pre_gateway_dispatch(event=event)
    assert event.source is original


@pytest.mark.asyncio
async def test_statuses_equal_real_key_render_and_pin(rig):
    from gateway.session import build_session_context_prompt
    renders, keys, pins = [], [], []
    for name in ('[执行中] [EP01] Foo / #123', '[需反馈] [EP01] Foo / #123'):
        event = rig.event(name)
        assert event.__dataclass_params__.frozen is False
        assert event.source.__dataclass_params__.frozen is False
        original, fields, attrs = event.source, asdict(event.source), dict(vars(event.source))
        assert await rig.runtime.pre_gateway_dispatch(event=event) is None
        assert event.source is not original
        assert event.source.chat_name == '[执行中] Guild / #[需反馈] parent / [EP01] Foo / #123'
        assert asdict(original) == fields
        assert asdict(event.source) == {**fields, 'chat_name': event.source.chat_name}
        for key in ('_transport_adapter_ref', '_authorization_profile_home', '_identity', '_trusted_sender_evidence'):
            assert getattr(event.source, key) is attrs[key]
        assert event.text == '/help [执行中] literal user text'
        ctx = context(event)
        renders.append(build_session_context_prompt(ctx).encode())
        keys.append(rig.runner._ephemeral_change_key(ctx, False))
        pins.append(rig.runner._pinned_session_context_prompt(ctx, False, 'sk'))
    assert keys[0] == keys[1]
    assert renders[0] == renders[1]
    assert pins[0] is pins[1]
    assert '[EP01] Foo / #123' in pins[0]
    assert rig.runtime.diagnostics['context_normalized'] == 2


@pytest.mark.asyncio
async def test_business_changes_still_rekey_and_unowned_brackets_remain(rig):
    pins, keys = [], []
    for name in ('[执行中] [EP01] Foo #123', '[需反馈] [EP02] Foo #123', '[legacyX] Foo #123'):
        event = rig.event(name)
        rig.runtime.owned_prefixes = ('[legacy.*]',)
        assert await rig.runtime.pre_gateway_dispatch(event=event) is None
        ctx = context(event)
        pins.append(rig.runner._pinned_session_context_prompt(ctx, False, 'sk'))
        keys.append(rig.runner._ephemeral_change_key(ctx, False))
    assert len(set(keys)) == len(set(pins)) == 3
    assert '[legacyX] Foo #123' in pins[-1]


@pytest.mark.asyncio
async def test_host_semantic_display_alias_mismatch_is_not_guessed(rig):
    with rig.formatter._semantic_thread_renames.attempt('123', '[需反馈] Opening', 'Host title'):
        event = rig.event('Host title')
    assert event.source.chat_name.endswith(' / [需反馈] Opening')
    original = event.source
    assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    assert event.source is original
    assert rig.runtime.diagnostics['context_suffix_unknown'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', ['static', 'first_message'])
async def test_known_forum_only_explicit_scope_and_unknown_parent_never(rig, scope):
    import discord
    parent = discord.ForumChannel(state=rig.bot._connection, guild=rig.guild,
        data={'id': '789', 'name': '[需反馈] forum', 'position': 0, 'type': 15})
    rig.guild._channels[789] = parent
    if scope == 'first_message':
        rig.runtime.operations = replace(rig.runtime.operations, scopes={}, enroll_parents=frozenset({'789'}))
    event = rig.event()
    original = event.source
    assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    if scope == 'static':
        assert event.source.chat_name == '[执行中] Guild / [需反馈] forum / [EP01] Foo / #123'
    else:
        assert event.source is original
    rig.guild._channels.clear()
    event = rig.event('[执行中] Foo')
    original = event.source
    assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    assert event.source is original
    assert rig.runtime.diagnostics['context_suffix_unknown'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', [10, 11, 12])
async def test_first_message_type_policy(rig, kind):
    import discord
    rig.runtime.operations = replace(rig.runtime.operations, scopes={}, enroll_parents=frozenset({'789'}))
    rig.thread._type = discord.ChannelType(kind)
    event = rig.event()
    original = event.source
    assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    assert (event.source is original) == (kind == 10)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['unscoped', 'excluded', 'dm', 'channel', 'telegram', 'no_thread',
    'wrong_chat', 'wrong_guild', 'wrong_parent', 'cache_miss', 'unknown_parent', 'forum_unknown',
    'suffix_mismatch', 'partial_suffix', 'no_prefix', 'empty', 'whitespace', 'closed', 'disabled'])
async def test_unsafe_or_unrelated_unchanged(rig, case):
    from gateway.config import Platform
    event = rig.event()
    ops = rig.runtime.operations
    if case == 'unscoped':
        rig.runtime.operations = replace(ops, scopes={})
    elif case == 'excluded':
        rig.runtime.operations = replace(ops, scopes={}, enroll_parents=frozenset({'789'}),
                                         exclude_threads=frozenset({'123'}))
    elif case in ('dm', 'channel'):
        event.source.chat_type = case
    elif case == 'telegram':
        event.source.platform = Platform.TELEGRAM
    elif case == 'no_thread':
        event.source.thread_id = None
    elif case == 'wrong_chat':
        event.source.chat_id = '999'
    elif case == 'wrong_guild':
        event.source.scope_id = event.source.guild_id = '999'
    elif case == 'wrong_parent':
        event.source.parent_chat_id = '999'
    elif case == 'cache_miss':
        rig.guild._threads.clear()
    elif case in ('unknown_parent', 'forum_unknown'):
        rig.guild._channels.clear()
        if case == 'forum_unknown':
            rig.thread._type = __import__('discord').ChannelType.news_thread
    elif case == 'suffix_mismatch':
        event.source.chat_name += ' changed after SDK observation'
    elif case == 'partial_suffix':
        event.source.chat_name = '[执行中] Guild / #parent / not-a-boundary' + rig.thread.name
    elif case in ('no_prefix', 'empty', 'whitespace'):
        event = rig.event({'no_prefix': '[EP01] Foo #123', 'empty': '[执行中] [需反馈]',
                           'whitespace': '[执行中] \n'}[case])
    elif case == 'closed':
        rig.runtime.closed = True
    elif case == 'disabled':
        rig.runtime.operations = replace(ops, enabled=False)
    original, before = event.source, dict(vars(event.source))
    assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    assert event.source is original and vars(event.source) == before
    if case in ('suffix_mismatch', 'partial_suffix', 'cache_miss', 'unknown_parent', 'forum_unknown'):
        assert rig.runtime.diagnostics['context_suffix_unknown'] == 1
    if case in ('empty', 'whitespace'):
        assert rig.runtime.diagnostics['context_empty_name'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('metadata', [False, True])
async def test_flag_off_exact_base_behavior_no_cache_lookup(rig, monkeypatch, metadata):
    from gateway.session import build_session_context_prompt
    rig.runtime.operations = replace(rig.runtime.operations, normalize_context=False, normalize_metadata=metadata)
    def forbidden(*args):
        raise AssertionError('flag off must not even consult SDK cache')
    monkeypatch.setattr(rig.bot, 'get_channel', forbidden)
    keys, renders = [], []
    for name in ('[执行中] Foo', '[需反馈] Foo'):
        event = rig.event(name)
        original, before = event.source, dict(vars(event.source))
        ctx = context(event)
        key = rig.runner._ephemeral_change_key(ctx, False)
        rendered = build_session_context_prompt(ctx).encode()
        pin = rig.runner._pinned_session_context_prompt(ctx, False, 'sk')
        assert await rig.runtime.pre_gateway_dispatch(event=event) is None
        assert event.source is original and vars(event.source) == before
        assert key == rig.runner._ephemeral_change_key(context(event), False)
        assert rendered == build_session_context_prompt(context(event)).encode()
        assert pin is rig.runner._pinned_session_context_prompt(context(event), False, 'sk')
        keys.append(key)
        renders.append(rendered)
    assert keys[0] != keys[1] and renders[0] != renders[1]
    assert not rig.runtime.diagnostics


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', ['static', 'dynamic', 'first_message'])
async def test_scope_and_owned_legacy_repeated_literal_prefixes(rig, scope):
    if scope == 'dynamic':
        rig.runtime.consumer = SimpleNamespace(scopes=dict(rig.runtime.operations.scopes), config=rig.runtime.config)
        rig.runtime.operations = replace(rig.runtime.operations, scopes={})
    elif scope == 'first_message':
        rig.runtime.operations = replace(rig.runtime.operations, scopes={}, enroll_parents=frozenset({'789'}))
    rig.runtime.owned_prefixes = ('[legacy.*]',)
    event = rig.event('[legacy.*]\t[需反馈] [执行中] [EP01] Foo #123')
    assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    assert event.source.chat_name.endswith(' / [EP01] Foo #123')
    assert '[legacy.*]' not in event.source.chat_name


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['cache', 'strip', 'replace'])
async def test_exception_atomic_and_bounded_diagnostic(rig, monkeypatch, failure):
    import thread_status.context_normalize as module
    event = rig.event()
    original, before = event.source, dict(vars(event.source))
    def broken(*args, **kwargs):
        raise RuntimeError('synthetic failure')
    if failure == 'cache':
        monkeypatch.setattr(rig.bot, 'get_channel', broken)
    else:
        monkeypatch.setattr(module, 'strip_prefixes' if failure == 'strip' else 'replace', broken)
    rig.runtime.diagnostics['context_normalize_error'] = 2**31 - 2
    for _ in range(3):
        assert await rig.runtime.pre_gateway_dispatch(event=event) is None
    assert event.source is original and vars(event.source) == before
    assert rig.runtime.diagnostics['context_normalize_error'] == 2**31 - 1


# This fixture uses real directory discovery and register(), not a fake plugin context.
from test_host_native import native  # noqa: E402,F401


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['before', 'after'])
@pytest.mark.parametrize('action', ['allow', 'rewrite', 'skip'])
async def test_registered_manager_and_host_dispatch_preserve_policy(native, rig, monkeypatch, order, action):  # noqa: F811
    from gateway.run import GatewayRunner
    manager, runtime, _ = native
    runtime.operations = replace(runtime.operations, normalize_context=True)
    runtime.native = rig.bot
    callback = runtime.pre_gateway_dispatch
    assert callback in manager.iter_hook_callbacks('pre_gateway_dispatch')
    seen = []
    def trusted_sender(*, event, **kwargs):
        seen.append((asyncio.get_running_loop(), event.source.user_id, event.source._trusted_sender_evidence))
        event.source.role_authorized = True
        return {'action': action, 'text': '/help rewritten by policy'}
    hooks = [trusted_sender, callback] if order == 'before' else [callback, trusted_sender]
    monkeypatch.setitem(manager._hooks, 'pre_gateway_dispatch', hooks)
    event = rig.event()
    evidence = event.source._trusted_sender_evidence
    authorized = []
    rig.runner.config = SimpleNamespace(multiplex_profiles=False)
    rig.runner._scale_to_zero_note_real_inbound = lambda: None
    def authorize(source):
        authorized.append(source)
        assert source.role_authorized is True
        assert source._trusted_sender_evidence is evidence
        assert source.chat_name.endswith(' / [EP01] Foo / #123')
        return True
    rig.runner._is_user_authorized_for_source = authorize
    rig.runner._admit_bot_message_for_source = lambda source: True
    admitted = await GatewayRunner._hm_admit_event(rig.runner, event)
    assert seen == [(asyncio.get_running_loop(), '42', evidence)]
    assert event.source.role_authorized is True
    assert event.source.chat_name.endswith(' / [EP01] Foo / #123')
    if action == 'skip':
        assert admitted is None and authorized == []
    else:
        result, source, internal = admitted
        assert authorized == [source] and source is event.source and internal is False
        assert result.source is event.source
        assert result.text == ('/help rewritten by policy' if action == 'rewrite' else event.text)
    runtime.native = None  # Fixture unload must not treat the unstarted SDK bot as a running adapter.
