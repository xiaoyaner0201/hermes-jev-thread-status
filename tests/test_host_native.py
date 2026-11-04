"""Source-grounded host integration: real PluginManager + real hook producers.

Run with scripts/test.py --host "$HERMES_SOURCE". No fake ctx. Network peers are
synthetic only; these tests do not claim a live gateway/cache/model canary.
"""
import asyncio
import copy

import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import pytest
import yaml

HOST = os.getenv('HERMES_SOURCE')
pytestmark = pytest.mark.skipif(not HOST, reason='explicit frozen HERMES_SOURCE required')
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def native(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_BUNDLED_PLUGINS', str(home / 'empty-bundled'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.chdir(home)
    plugin = home / 'plugins' / 'discord-thread-status'
    plugin.mkdir(parents=True)
    shutil.copy(ROOT / 'plugin.yaml', plugin)
    shutil.copy(ROOT / '__init__.py', plugin)
    shutil.copytree(ROOT / 'thread_status', plugin / 'thread_status', ignore=shutil.ignore_patterns('__pycache__'))
    vocabulary = home / 'vocabulary.yaml'
    shutil.copy(ROOT / 'examples' / 'discord.yaml', vocabulary)
    operations = {'enabled': True, 'title_updates': True, 'normalize_metadata': True,
                  'enrollments': [{'thread_id': '123', 'guild_id': '456', 'parent_id': '789',
                                   'task_id': 'synthetic-task', 'kind': 'task', 'keep_open': False}]}
    (home / 'config.yaml').write_text(yaml.safe_dump({'plugins': {'enabled': ['discord-thread-status'],
        'entries': {'discord-thread-status': {'settings': {'vocabulary_file': str(vocabulary), 'operations': operations}}}}}))
    from hermes_cli.plugins import get_plugin_manager
    manager = get_plugin_manager()
    manager.discover_and_load()
    loaded = manager._plugins['discord-thread-status']
    assert loaded.enabled and not loaded.error, loaded.error
    module = next(cb.__self__ for cb in manager._hooks['post_gateway_admission'] if cb.__module__.startswith('hermes_plugins.discord_thread_status'))
    yield manager, module, home
    manager.unload()


def test_native_doctor_defaults_off(native):
    _, _, home = native
    from hermes_cli.plugin_dev import doctor_plugin
    report = doctor_plugin(home / 'plugins/discord-thread-status')
    (ROOT / '.artifacts/native-doctor.log').write_text(report.format_text())
    assert report.ok, report.format_text()
    assert report.registered_hooks == () and report.registered_tools == ()
    assert all(f.level == 'warning' for f in report.findings)


@pytest.mark.asyncio
async def test_native_discovery_admission_tool_final_and_cleanup(native):
    manager, runtime, home = native
    from thread_status.integration import HOOKS
    assert set(HOOKS) <= set(manager._hooks)
    assert manager.get_platform_handler_factories('discord')
    assert 'discord-thread-status.vocabulary' in manager._system_prompt_sections
    # Real SDK Bot, no login/connect/socket. The peer is labelled synthetic below.
    import discord
    from discord.ext import commands
    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    runtime.factory(bot, SimpleNamespace())
    await runtime.boot_task
    from test_consumer_closure import SyntheticDiscord
    from dataclasses import replace
    peer = SyntheticDiscord()
    peer.view = replace(peer.view, guild='456', parent='789')
    async def human(thread, message):
        return {'id': message, 'author_id': '42', 'bot': False, 'content': 'synthetic request'}
    peer.get_message = human
    runtime.consumer.peer = peer
    runtime.consumer.closure.peer = peer
    from gateway.run_inbound_consumer import run_post_admission_hook
    from gateway.session import SessionSource
    from gateway.config import Platform
    source = SessionSource(platform=Platform.DISCORD, chat_id='123', thread_id='123', chat_type='thread',
                           guild_id='456', user_id='42', chat_name='Business [42]')
    result = await run_post_admission_hook(SimpleNamespace(config=SimpleNamespace(multiplex_profiles=False)),
            SimpleNamespace(message_id='10', text='synthetic request'), source, 'native-session-key')
    assert result == (False, None)  # host continues; never consume the real user dispatch
    await asyncio.sleep(0)
    await asyncio.gather(*runtime.jobs)
    await runtime.consumer.drain()
    assert peer.view.name.startswith('[执行中] ')
    from gateway.run import GatewayRunner
    from gateway.session import SessionContext
    from gateway.session_context import set_current_session_id, clear_session_vars
    source.message_id = '10'
    context = SessionContext(source=source, connected_platforms=[Platform.DISCORD], home_channels={},
                             session_key='native-session-key')
    tokens = GatewayRunner._set_session_env(SimpleNamespace(adapters={}), context)
    set_current_session_id('sid')
    from agent.turn_context import _collect_pre_llm_call_context
    class BoundAgent(SimpleNamespace):
        pass
    agent = BoundAgent(session_id='sid', model='codex/synthetic-model', _persist_disabled=False,
                            platform='discord', _current_turn_id='turn', _current_task_id='task',
                            _gateway_session_key='native-session-key')
    from agent.subagent_lifecycle import bind_subagent_parent
    binding = bind_subagent_parent(agent)
    binding.__enter__()
    _collect_pre_llm_call_context(agent, effective_task_id='task', turn_id='turn',
                                 original_user_message='synthetic', messages=[], conversation_history=[])
    await asyncio.sleep(0)
    assert runtime.turns[('sid', 'turn')][0] == '123'
    # Actual terminal tool-completion producer, not direct-callback fake ctx.
    from model_tools import _emit_post_tool_call_hook
    _emit_post_tool_call_hook(function_name='terminal', function_args={}, result='SYNTHETIC result',
                             session_id='sid', turn_id='turn', tool_call_id='tool1', status='ok')
    # Actual host final hook producer; crucially it does not prove delivery.
    from agent.turn_finalizer import _apply_output_hooks
    import logging
    agent = SimpleNamespace(session_id='sid', model='codex/synthetic-model', _persist_disabled=False,
                            platform='discord')
    _apply_output_hooks(agent, 'synthetic final', logging.getLogger('test'), platform='discord',
                        effective_task_id='task', turn_id='turn', original_user_message='synthetic', messages=[])
    clear_session_vars(tokens)
    binding.__exit__(None, None, None)
    await asyncio.sleep(0)
    await runtime.consumer.drain()
    assert runtime.diagnostics['assistant_delivery_unproven'] == 1
    assert runtime.consumer.diagnostics['jev_unavailable'] >= 1
    assert runtime.diagnostics['native_tool_message'] == 1
    assert runtime.diagnostics['native_assistant_message'] == 1
    assert not runtime.store.candidates()
    manager.unload()
    await asyncio.sleep(0)
    if runtime.close_task:
        await runtime.close_task
    assert runtime.consumer.worker is None and not runtime.jobs and not runtime.listeners
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                and t.get_name().startswith('discord-thread-status')]
    await bot.close()


@pytest.mark.asyncio
async def test_real_sdk_archive_http_failure_bounds_and_get_verification(tmp_path, monkeypatch):
    from tests.fakes.platforms.discord_standin import DiscordStandin, GUILD_ID
    import discord
    from discord.ext import commands
    from thread_status.discord_peer import DiscordPeer
    from thread_status.closure import Closure, Enrollment, WorkFacts, Receipt
    from thread_status.store import Store
    from thread_status.jev import Decision
    from test_consumer_closure import config
    peer = DiscordStandin()
    parent, thread = '1300000000000000001', '1400000000000000001'
    peer.add_text_channel(parent, 'synthetic-parent')
    peer._make_thread(parent, thread, {'name': 'SYNTHETIC archive target'})
    peer.start()
    monkeypatch.setattr(discord.http.Route, 'BASE', peer.api_base)
    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    store = Store(tmp_path / 'sdk-state.db')
    try:
        await bot.login(peer.token)  # Synthetic REST login only; no gateway connection.
        data = peer._guild_payload()
        data['channels'], data['threads'] = [peer.channels[parent]], [peer.channels[thread]]
        guild = discord.Guild(data=data, state=bot._connection)
        bot._connection._guilds[int(GUILD_ID)] = guild
        sdk = DiscordPeer(bot)
        scopes = {thread: Enrollment(thread, GUILD_ID, parent, 'task-1', 'task', False)}
        c = Closure(store, sdk, scopes, config(), lambda _: WorkFacts('task-1', 'synthetic-ledger', 0, 0, 0, False, '999'),
                    enabled=True, exclusive_writer=True, clock=lambda: 101, attempts=2)
        c.set_generation(thread, 1)
        r = Receipt(thread, 'task-1', 'synthetic', '10', 100, 1, 'final')
        assert await c.consider(config().prefixes[-1], Decision('s0', True, True), r)
        peer.fail('edit_channel', {'message': 'SYNTHETIC forbidden', 'code': 50013}, status=403, times=1)
        original_archive = sdk.archive
        async def uncertain_archive(target, archived):
            try:
                await original_archive(target, archived)
            except Exception:
                # After a possibly-applied PATCH, exhaust recovery reads, not
                # blind repeat archive writes. A verified-open GET would retire it.
                peer.fail('get_channel', {'message': 'SYNTHETIC read unavailable', 'code': 50013}, status=403, times=1)
                raise
        sdk.archive = uncertain_archive
        for _ in range(5):
            await c.tick()
        assert len(peer.calls_of('edit_channel')) == 1
        assert store.candidates()[thread]['phase'] == 'blocked'
        assert store.results()[thread] == 'archive_failed'
        c.invalidate(thread, 'new_human_activity')
        await c.tick()
        from dataclasses import replace
        assert await c.consider(config().prefixes[-1], Decision('s0', True, True), replace(r, generation=2))
        await c.tick()
        assert (await sdk.get_thread(thread)).archived
        assert store.results()[thread] == 'archived_verified'
        writes = peer.calls_of('edit_channel')
        assert all(c.params.get('archived') is True and 'locked' not in c.params and 'name' not in c.params for c in writes)
        assert peer.calls_of('get_channel')[-1].at >= writes[-1].at
    finally:
        await bot.close()
        store.close()
        peer.stop()


@pytest.mark.parametrize('mode', ['chat', 'responses', 'anthropic'])
def test_actual_host_constructors_metadata_and_key_gap(native, mode):
    _, runtime, _ = native
    from gateway.session import SessionSource, SessionContext, build_session_context_prompt
    from gateway.config import Platform
    from agent.transports.codex import ResponsesApiTransport
    from agent.transports.chat_completions import ChatCompletionsTransport
    from agent.transports.anthropic import AnthropicTransport
    from hermes_cli.middleware import apply_llm_request_middleware
    from plugins.platforms.discord.adapter_thread_titles import DiscordThreadTitlesMixin, SemanticThreadRenames
    from thread_status.discord_peer import metadata_path
    formatter = DiscordThreadTitlesMixin()
    formatter._semantic_thread_renames = SemanticThreadRenames()
    formatter._is_forum_parent = lambda _: False
    guild = SimpleNamespace(name='Synthetic Guild')
    parent = SimpleNamespace(name='parent', guild=guild)
    outputs, keys, ephemeral_keys = [], [], []
    for prefix in ('[执行中]', '[制作中]', '[已完成]'):
        thread = SimpleNamespace(id=123, name=prefix + ' [42] Human / title', guild=guild, parent=parent)
        runtime.metadata_paths['123'] = metadata_path(thread)
        source = SessionSource(platform=Platform.DISCORD, chat_id='123', chat_name=formatter._format_thread_chat_name(thread),
                               thread_id='123', chat_type='thread', user_id='42', guild_id='456')
        context = SessionContext(source=source, connected_platforms=[Platform.DISCORD], home_channels={})
        from gateway.run_agent_cache import GatewayAgentCacheMixin
        ephemeral_keys.append(GatewayAgentCacheMixin._ephemeral_change_key(context, False))
        prompt = build_session_context_prompt(context)
        messages = [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': '[执行中] user untouched'}]
        params = {'session_id': 'scope-1', 'provider': 'custom:synthetic', 'base_url': 'https://synthetic.invalid/v1',
                  'supports_prompt_cache_key': True}
        if mode == 'responses':
            request = ResponsesApiTransport().build_kwargs(model='codex/synthetic-model', messages=messages, tools=[], **params)
        elif mode == 'chat':
            request = ChatCompletionsTransport().build_kwargs(model='codex/synthetic-model', messages=messages, tools=[], **params)
        else:
            request = AnthropicTransport().build_kwargs(model='synthetic-anthropic', messages=messages, tools=[], **params)
        original = copy.deepcopy(request)
        rewritten = apply_llm_request_middleware(request, platform='discord', session_id='scope-1').payload
        assert request == original
        if mode == 'responses':
            outputs.append(rewritten['instructions'])
            assert rewritten['input'] == request['input']
        elif mode == 'chat':
            outputs.append(rewritten['messages'][0]['content'])
            assert rewritten['messages'][1:] == request['messages'][1:]
        else:
            outputs.append(rewritten['system'])
            assert rewritten['messages'] == request['messages']
        if 'prompt_cache_key' in request:
            assert rewritten['prompt_cache_key'] == request['prompt_cache_key']
            keys.append(request['prompt_cache_key'])
        request['prompt_cache_key'] = 'explicit-custom'
        assert apply_llm_request_middleware(request, platform='discord').payload['prompt_cache_key'] == 'explicit-custom'
    assert outputs[0] == outputs[1] == outputs[2]
    assert len(set(ephemeral_keys)) == 3
    if keys:
        # Reproducible public API gap, not a fake claim that stable text fixes the key.
        assert len(set(keys)) == 3
        assert 'cache_key' in runtime.report()['capability_gaps']
