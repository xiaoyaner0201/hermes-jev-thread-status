"""Real host producers/context dispatch; peers explicitly synthetic, no bind_turn."""
import asyncio
from contextlib import contextmanager
from dataclasses import replace
import logging
import os

from types import SimpleNamespace
import pytest
import test_host_native
from test_consumer_closure import SyntheticDiscord
from thread_status.jev import Decision

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='frozen host required')
native = test_host_native.native  # shared real PluginManager fixture


@contextmanager
def host_context(sid='sid', key='native-key', thread='123', scope='456', profile='', message='10'):
    from gateway.run import GatewayRunner
    from gateway.session import SessionContext, SessionSource
    from gateway.config import Platform
    from gateway.session_context import clear_session_vars, set_current_session_id
    source = SessionSource(platform=Platform.DISCORD, chat_id=thread, thread_id=thread, chat_type='thread',
                           scope_id=scope, parent_chat_id='789', user_id='42', message_id=message, profile=profile)
    context = SessionContext(source, [Platform.DISCORD], {}, session_key=key)
    tokens = GatewayRunner._set_session_env(SimpleNamespace(adapters={}), context)
    set_current_session_id(sid)
    try:
        from agent.subagent_lifecycle import bind_subagent_parent
        class BoundAgent(SimpleNamespace):
            pass
        agent = BoundAgent(session_id=sid, _current_turn_id='turn', _current_task_id='task',
                                _gateway_session_key=key)
        with bind_subagent_parent(agent):
            yield source
    finally:
        clear_session_vars(tokens)


def pre(sid='sid', turn='turn'):
    from agent.turn_context import _collect_pre_llm_call_context
    agent = SimpleNamespace(session_id=sid, model='codex/synthetic-model', platform='discord', _persist_disabled=False)
    _collect_pre_llm_call_context(agent, effective_task_id='task', turn_id=turn,
                                 original_user_message='SYNTHETIC request', messages=[], conversation_history=[])


def tool(sid='sid', turn='turn', identity='tool'):
    from model_tools import _emit_post_tool_call_hook
    _emit_post_tool_call_hook(function_name='terminal', function_args={}, result='SYNTHETIC tool complete',
                             session_id=sid, turn_id=turn, tool_call_id=identity, status='ok')


def final(sid='sid', turn='turn', body='SYNTHETIC visible final'):
    from agent.turn_finalizer import _apply_output_hooks
    _apply_output_hooks(SimpleNamespace(session_id=sid, model='codex/synthetic-model', _persist_disabled=False), body,
                        logging.getLogger('test'), platform='discord', effective_task_id='task', turn_id=turn,
                        original_user_message='SYNTHETIC request', messages=[])


async def boot(runtime):
    import discord
    from discord.ext import commands
    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    runtime.factory(bot, SimpleNamespace())
    await runtime.boot_task
    peer = SyntheticDiscord()
    peer.view = replace(peer.view, guild='456', parent='789')
    async def human(thread, message):
        return {'id': message, 'author_id': '42', 'bot': False, 'content': 'SYNTHETIC request'}
    peer.get_message = human
    runtime.consumer.peer = runtime.consumer.closure.peer = peer
    from gateway.run_inbound_consumer import run_post_admission_hook
    with host_context() as source:
        await run_post_admission_hook(SimpleNamespace(config=SimpleNamespace(multiplex_profiles=False)),
            SimpleNamespace(message_id='10', text='SYNTHETIC request'), source, 'native-key')
    await asyncio.sleep(0)
    await asyncio.gather(*runtime.jobs)
    await runtime.consumer.drain()
    return bot, peer


@pytest.mark.asyncio
async def test_context_propagation_concurrent_sessions_stage_and_duplicates(native):
    manager, runtime, _ = native
    bot, peer = await boot(runtime)
    calls = []
    class Judge:
        async def decide(self, config, candidates, state):
            calls.append(state)
            return Decision('s0', False, False)
        async def aclose(self):
            pass
    runtime.consumer.jev = Judge()
    try:
        async def own():
            with host_context():
                pre()
                await asyncio.sleep(0)
                tool()
                from run_agent import AIAgent
                class Visible(AIAgent):
                    session_id, model, provider, platform = 'sid', 'codex/synthetic-model', 'custom:synthetic', 'discord'
                    _current_turn_id, _api_call_count = 'turn', 1
                Visible.__new__(Visible)._emit_interim_assistant_message({'role': 'assistant', 'content': 'SYNTHETIC complete stage'})
                # Real stream observers run on their own Context-copied worker.
                await asyncio.to_thread(__import__('agent.plugin_stream_hooks', fromlist=['_dispatchers'])._dispatchers[
                    ('on_interim_message', id(manager._hooks['on_interim_message'][0]))].events.join)
                final()
                tool()  # duplicate native tool ID
                final()  # duplicate final producer
        async def unrelated():
            with host_context('other', 'other-key', '999', '888'):
                pre('other', 'other-turn')
                tool('other', 'other-turn', 'other-tool')
                await asyncio.sleep(0)
                final('other', 'other-turn', 'SYNTHETIC unrelated')
        await asyncio.gather(own(), unrelated())
        await asyncio.sleep(0)
        await runtime.consumer.drain()
        assert runtime.diagnostics['native_tool_message'] == 1
        assert runtime.diagnostics['native_assistant_message'] == 2
        assert len(calls) == 1
        assert len(calls[0]['events']) == 4
        assert 'unrelated' not in str(calls)
        assert runtime.consumer.diagnostics['duplicate'] == 2
        assert not runtime.store.candidates()
        assert peer.view.name.startswith('[执行中]')
    finally:
        await runtime.aclose()
        await bot.close()
        from agent.plugin_stream_hooks import shutdown_plugin_stream_hook_dispatcher
        shutdown_plugin_stream_hook_dispatcher()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['env_only', 'wrong_id', 'empty_turn', 'scope', 'profile', 'child', 'internal', 'busy', 'reset', 'internal_reuses_human'])
async def test_native_context_cannot_borrow_route(native, monkeypatch, case):
    _, runtime, _ = native
    bot, peer = await boot(runtime)
    try:
        with host_context():
            pre()
            await asyncio.sleep(0)
        baseline = len(peer.patches)
        if case == 'env_only':
            from gateway.session_context import reset_session_vars
            reset_session_vars()
            monkeypatch.setenv('HERMES_SESSION_ID', 'sid')
            monkeypatch.setenv('HERMES_SESSION_THREAD_ID', '123')
            tool()
        else:
            with host_context(scope='999' if case == 'scope' else '456',
                              profile='unrelated' if case == 'profile' else '',
                              message='internal-id' if case == 'internal' else '10'):
                if case == 'wrong_id':
                    tool('different')
                elif case == 'empty_turn':
                    tool(turn='')
                elif case == 'child':
                    from agent.delegation_context import delegated_child_context
                    with delegated_child_context('sid'):
                        tool()
                elif case in ('busy', 'reset'):
                    if case == 'busy':
                        runtime.consumer.human_activity('123')  # SDK invalidation, not admission
                    else:
                        runtime._reset('sid', 'new-sid')
                    pre()
                    await asyncio.sleep(0)
                    tool()
                elif case == 'internal_reuses_human':
                    pre(turn='internal-turn')
                    await asyncio.sleep(0)
                    tool(turn='internal-turn')
                else:
                    tool()
        await asyncio.sleep(0)
        await runtime.consumer.drain()
        assert runtime.diagnostics['native_tool_message'] == 0
        assert len(peer.patches) == baseline
    finally:
        await runtime.aclose()
        await bot.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['good', 'override', 'ambiguous', 'failure', 'unknown', 'builtin', 'manual', 'llm'])
async def test_public_native_title_route_fails_closed_before_plugin_llm(native, monkeypatch, case):
    _, runtime, home = native
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, Error
    from tests.fakes import fake_llm_provider
    # Labelled synthetic provider declares the same model it was asked to serve.
    monkeypatch.setattr(fake_llm_provider, 'MODEL_ID', 'codex/synthetic-model')
    import yaml
    cfg_path = home / 'config.yaml'
    cfg = yaml.safe_load(cfg_path.read_text())
    server = FakeLLMServer(aux=lambda _: Error(503, 'SYNTHETIC unavailable') if case == 'failure'
                           else Text('{"status":"NO_CHANGE","title":"Business [42] new semantic task"}' if case == 'ambiguous'
                                     else 'Business [42] new semantic task'), api_key='SYNTHETIC-ONLY')
    other = FakeLLMServer(aux=lambda _: Text('SYNTHETIC forbidden fallback'))
    server.start()
    other.start()
    try:
        cfg.update(model={'provider': 'custom:synthetic', 'default': 'codex/synthetic-model', 'base_url': server.base_url},
                   custom_providers=[{'name': 'synthetic', 'base_url': server.base_url, 'api_key': 'SYNTHETIC-ONLY',
                                      'api_mode': 'chat_completions'}],
                   auxiliary={'title_generation': {'model_upgrade_enabled': False}})
        cfg['plugins']['entries']['discord-thread-status']['llm'] = {
            'allow_provider_override': True, 'allowed_providers': ['custom:synthetic'],
            'allow_model_override': True, 'allowed_models': ['codex/synthetic-model']}
        cfg['custom_providers'].append({'name': 'unrelated', 'base_url': other.base_url,
                                        'api_key': 'SYNTHETIC-ONLY', 'api_mode': 'chat_completions'})
        cfg['fallback_model'] = {'provider': 'custom:unrelated', 'model': 'forbidden'}
        if case == 'unknown':
            cfg['plugins']['entries']['discord-thread-status'].pop('llm')
        if case == 'builtin':
            cfg['auxiliary']['title_generation']['model_upgrade_enabled'] = True
        if case == 'override':
            cfg['model'] = {'provider': 'custom:unrelated', 'default': 'different-persisted-default'}
        cfg_path.write_text(yaml.safe_dump(cfg))
        bot, peer = await boot(runtime)
        db = runtime.session_db
        db.create_session('sid', source='discord', model='codex/synthetic-model')
        assert db.set_auto_title('sid', 'Business [42]', source='derived')
        if case == 'manual':
            db.set_session_title('sid', 'Business [42]')
        if case == 'llm':
            assert db.set_auto_title('sid', 'Business [42]', source='llm')
        db.create_session('unrelated', source='discord', model='codex/synthetic-model')
        from agent.auxiliary_client import set_runtime_main, reset_runtime_main
        from test_tail_titles import Judge
        class RenameOnly(Judge):
            async def decide(self, config, candidates, state):
                self.calls.append(state)
                return Decision('NO_CHANGE', False, False, True, case == 'ambiguous')
        runtime.consumer.jev = RenameOnly()
        try:
            with host_context():
                token = set_runtime_main('custom:synthetic', 'codex/synthetic-model', base_url=server.base_url,
                                         api_key='SYNTHETIC-ONLY', api_mode='chat_completions', session_id='sid')
                try:
                    pre()
                    await asyncio.sleep(0)
                    final()
                finally:
                    reset_runtime_main(token)
            await asyncio.sleep(0)
            await runtime.consumer.drain()
            assert not other.requests
            assert not server.requests  # Even identical labels cannot pin endpoint/auth at dispatch.
            assert db.get_session_title('sid') == 'Business [42]'
            assert peer.view.name == '[执行中] Business [42]'
            assert db.get_session_title('unrelated') is None
            assert runtime.consumer.diagnostics['native_bound_route_unavailable'] == 1
            assert runtime.consumer.diagnostics['native_title_verified'] == 0
            assert runtime.consumer.diagnostics['title_projection_verified'] == 0
            assert runtime.consumer.diagnostics[
                'ambiguity_check_failed' if case == 'ambiguous' else 'title_generation_failed'] == 1
            if case in ('llm', 'manual'):
                assert not db.set_auto_title('sid', 'overwrite protected', source='llm')
                return
            # Positive metadata-only control: the public provenance-safe first
            # upgrade still works; route rejection is not a SessionDB failure.
            assert db.set_auto_title('sid', 'Business [42] new semantic task', source='llm')
            assert db.get_session_title_source('sid') == 'llm'
            # Essential frozen-host gap: automatic llm -> llm rewrite is rejected,
            # and a manual rename cannot be overwritten even by the initial upgrade.
            assert not db.set_auto_title('sid', 'another automatic topic', source='llm')
            db.set_session_title('sid', 'Human title')
            assert not db.set_auto_title('sid', 'overwrite human', source='llm')
            assert db.get_session_title('sid') == 'Human title'
        finally:
            await runtime.aclose()
            await bot.close()
    finally:
        server.stop()
        other.stop()


@pytest.mark.asyncio
async def test_native_compression_rebind_and_old_session_rejection(native):
    _, runtime, _ = native
    bot, _ = await boot(runtime)
    try:
        db = runtime.session_db
        db.create_session('sid', source='discord')
        with host_context():
            pre()
        await asyncio.sleep(0)
        await runtime.consumer.drain()
        db.end_session('sid', 'compression')
        db.create_session('compressed', source='discord', parent_session_id='sid')
        assert db.get_compression_tip('sid') == 'compressed'
        with host_context('compressed'):
            tool('compressed', identity='after-compression')
        await asyncio.sleep(0)
        await runtime.consumer.drain()
        assert runtime.diagnostics['native_compression_rebound'] == 1
        assert runtime.diagnostics['native_tool_message'] == 1
        with host_context():
            tool(identity='obsolete-parent')
        await asyncio.sleep(0)
        await runtime.consumer.drain()
        assert runtime.diagnostics['native_tool_message'] == 1
        assert runtime.diagnostics['ended_session_output_rejected'] == 1
    finally:
        await runtime.aclose()
        await bot.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['empty', 'raw_mismatch', 'task_mismatch', 'detached', 'parent', 'muted'])
async def test_actual_agent_and_raw_source_corroboration(native, case):
    _, runtime, _ = native
    bot, _ = await boot(runtime)
    try:
        from agent.subagent_lifecycle import get_active_subagent_parent
        from gateway.session_context import set_current_session_id
        with host_context():
            agent = get_active_subagent_parent()
            set_current_session_id('other' if case == 'raw_mismatch' else '')
            if case == 'task_mismatch':
                agent._current_task_id = 'other-task'
            elif case == 'detached':
                agent._persist_disabled = True
            elif case == 'parent':
                agent._parent_session_id = 'parent'
            elif case == 'muted':
                agent._mute_notification_reply = True
            pre()
            await asyncio.sleep(0)
            tool()
            final()
        await asyncio.sleep(0)
        await runtime.consumer.drain()
        if case == 'empty':
            assert runtime.diagnostics['native_empty_raw_id_bound'] == 1
            assert runtime.diagnostics['native_tool_message'] == 1
            assert runtime.diagnostics['native_assistant_message'] == 1
        else:
            assert not runtime.turns
            assert runtime.diagnostics['native_tool_message'] == 0
            assert runtime.diagnostics['native_assistant_message'] == 0
    finally:
        await runtime.aclose()
        await bot.close()
