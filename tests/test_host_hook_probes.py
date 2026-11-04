"""Host hook probes: actual implementation, pinned host producers, synthetic peers only."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from test_dynamic_enrollment import runtime_at, settle, admit, SOURCE, KEY
from thread_status.config import parse


def host_runner(key, agent=None):
    from gateway.run import GatewayRunner
    runner = object.__new__(GatewayRunner)
    runner.config = {}
    runner.hooks = SimpleNamespace(emit_collect=AsyncMock(return_value=[]))
    runner._check_slash_access = lambda *a: None
    runner._running_agents = {} if agent is None else {key: agent}
    runner.session_store = SimpleNamespace(get_or_create_session=lambda source: SimpleNamespace(session_key=key))
    runner.adapters = {}
    runner._delivery_adapter_for = lambda source: None
    state = SimpleNamespace(turn=SimpleNamespace(agent=agent), persistent=SimpleNamespace(pending_command_text=None))
    runner._peek_session_state = lambda key: state
    runner._interrupt_running_turn = lambda *a, **kw: 1
    runner._drop_turn_slot = lambda *a, **kw: None
    return runner


def event(text='/stop', user='42'):
    from gateway.session import SessionSource
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent
    source = SessionSource(platform=Platform.DISCORD, chat_id='123', thread_id='123', chat_type='thread',
                           scope_id='456', user_id=user)
    return MessageEvent(text=text, source=source)


@pytest.mark.asyncio
async def test_idle_stop_preserves_host_confirmed_contract(tmp_path, monkeypatch):
    static = {'thread_id': '123', 'guild_id': '456', 'parent_id': '789', 'task_id': 'task', 'kind': 'task'}
    async with runtime_at(tmp_path, enrollments=[static], enroll_parents=[]) as (rt, peer, _):
        import hermes_cli.plugins as plugins
        import tools.async_delegation as delegation
        monkeypatch.setattr(delegation, 'interrupt_for_session', lambda **kw: 0)
        calls = []
        def pre(**kw):
            calls.append(('pre_command', kw))
            rt.command(**kw)
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', pre)
        original = plugins.invoke_hook
        def invoke(name, **kw):
            calls.append((name, kw))
            if name == 'agent_loop_stopped':
                rt.stopped(**kw)
            else:
                return original(name, **kw)
        monkeypatch.setattr(plugins, 'invoke_hook', invoke)
        rt.sessions[KEY] = '123'
        runner, e = host_runner(KEY), event()
        await runner._hm_command_hooks(e, e.source, KEY, 'stop', 'stop')
        result = await runner._handle_stop_command(e)
        await settle(rt)
        print('IDLE_STOP', {'reply': str(result), 'hooks': [x[0] for x in calls], 'patches': peer.patches,
                            'status': rt.consumer.current_status.get('123')})
        assert 'no active' in str(result).lower()
        assert [x[0] for x in calls] == ['pre_command']
        assert peer.patches == [], 'idle /stop must invalidate only, not report a successful interruption'


@pytest.mark.asyncio
@pytest.mark.parametrize('pending', [False, True])
async def test_running_and_pending_stop_real_host_effect_producer(tmp_path, monkeypatch, pending):
    from gateway.run import _AGENT_PENDING_SENTINEL
    async with runtime_at(tmp_path) as (rt, peer, _):
        admit(rt)
        await settle(rt)
        import hermes_cli.plugins as plugins
        import tools.async_delegation as delegation
        monkeypatch.setattr(delegation, 'interrupt_for_session', lambda **kw: 0)
        hooks = []
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', lambda **kw: hooks.append(('pre_command', kw)))
        def invoke(name, **kw):
            hooks.append((name, kw))
            if name == 'agent_loop_stopped':
                rt.stopped(**kw)
        monkeypatch.setattr(plugins, 'invoke_hook', invoke)
        agent = _AGENT_PENDING_SENTINEL if pending else SimpleNamespace(session_id='sid')
        runner, e = host_runner(KEY, agent), event()
        result = await runner._hm_handle_running_session_message(e, e.source, KEY)
        await settle(rt)
        print('RUNNING_STOP', {'pending': pending, 'reply': str(result), 'hooks': hooks, 'patches': peer.patches})
        assert [x[0] for x in hooks] == ([] if pending else ['agent_loop_stopped'])
        assert len(peer.patches) == (1 if pending else 2)
        assert rt.consumer.current_status['123'] == ('[执行中]' if pending else '[已暂停]')


@pytest.mark.asyncio
async def test_configured_alias_args_and_first_match_from_host(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, peer, _):
        cfg = parse({'prefixes': [
            {'display': '[first]', 'description': 'first', 'triggers': {'command_list': ['/reset special']}},
            {'display': '[second]', 'description': 'second', 'triggers': {'command_list': ['/reset special']}}]})
        rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
        # Source for an unmodified normal alias; command shape/args come from the real host.
        monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '10', 'command': '/reset special'})
        import hermes_cli.plugins as plugins
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', rt.command)
        runner, e = host_runner(KEY), event('/reset special')
        result = await runner._hm_resolve_command(e, e.source, KEY)
        await settle(rt)
        print('ALIAS_ARGS', result, peer.patches)
        assert rt.consumer.current_status['123'] == '[first]'


@pytest.mark.asyncio
async def test_quick_alias_first_event_is_not_lost(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, peer, _):
        cfg = parse({'prefixes': [{'display': '[model]', 'description': 'model',
                                 'triggers': {'command_list': ['/model synthetic-model']}}]})
        rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
        monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '10', 'command': '/fastmodel'})
        import hermes_cli.plugins as plugins
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', rt.command)
        runner, e = host_runner(KEY), event('/fastmodel')
        runner.config = {'quick_commands': {'fastmodel': {'type': 'alias', 'target': '/model synthetic-model'}}}
        result = await runner._hm_resolve_command(e, e.source, KEY)
        await settle(rt)
        print('QUICK_ALIAS', {'resolved': result, 'rewritten_text': e.text, 'diagnostics': dict(rt.diagnostics), 'patches': peer.patches})
        assert e.text == '/model synthetic-model'
        assert '123' in rt.consumer.scopes, 'real host alias rewrite must still enroll its qualifying thread'
        assert rt.consumer.current_status['123'] == '[model]'


@pytest.mark.asyncio
@pytest.mark.parametrize('already_enrolled', [False, True])
async def test_empty_literal_args_do_not_inherit_effect_label_ambiguity(tmp_path, monkeypatch, already_enrolled):
    async with runtime_at(tmp_path) as (rt, peer, _):
        cfg = parse({'prefixes': [
            {'display': '[qualified]', 'description': 'qualified', 'triggers': {'command_list': ['/reset special']}},
            {'display': '[bare]', 'description': 'bare', 'triggers': {'command_list': ['/reset']}}]})
        rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
        monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '10', 'command': '/reset'})
        if already_enrolled:
            from thread_status.closure import Enrollment
            assert rt.consumer.enroll(Enrollment('123', '456', '789', '123', 'task', True))
            rt.sessions[KEY] = '123'
        import hermes_cli.plugins as plugins
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', rt.command)
        runner, e = host_runner(KEY), event('/reset')
        resolved = await runner._hm_resolve_command(e, e.source, KEY)
        await settle(rt)
        print('EMPTY_LITERAL_ARGS', {'already_enrolled': already_enrolled, 'resolved': resolved,
                                     'status': rt.consumer.current_status.get('123'), 'patches': peer.patches})
        assert cfg.route('command', '/reset').direct.display == '[bare]'
        assert rt.consumer.current_status.get('123') == '[bare]', 'empty args are known literal args, not unknown effect-label arguments'


# Real PluginManager and real SDK objects are used for the bootstrap/cache probes.
import test_host_native
native = test_host_native.native


@pytest.mark.asyncio
async def test_older_context_bootstrap_cannot_overtake_new_human_admission(native):
    from test_dynamic_native import boot_dynamic
    from test_native_context_titles import host_context, tool
    from gateway.run_inbound_consumer import run_post_admission_hook
    _, rt, _ = native
    bot, peer = await boot_dynamic(rt)
    entered, release = asyncio.Event(), asyncio.Event()
    original = peer.get_message
    async def gated(thread, message):
        if message == '10':
            entered.set()
            await release.wait()
        return await original(thread, message)
    peer.get_message = gated
    try:
        with host_context(key='native-key', message='10'):
            tool(identity='old-context')
            await asyncio.wait_for(entered.wait(), 2)
            with host_context(sid='new-sid', key='native-key', message='11') as source:
                await run_post_admission_hook(SimpleNamespace(config=SimpleNamespace(multiplex_profiles=False)),
                    SimpleNamespace(message_id='11', text='Synthetic newer user work'), source, 'native-key')
                for _ in range(100):
                    await asyncio.sleep(0)
                await rt.consumer.drain()
            before = rt.consumer.generations['123']
            print('CONTEXT_BEFORE', {'generation': before, 'request': rt.consumer.request.get('123'), 'admissions': dict(rt.admissions)})
            release.set()
            await settle(rt)
            print('CONTEXT_AFTER', {'generation': rt.consumer.generations['123'], 'request': rt.consumer.request.get('123'),
                                  'admissions': dict(rt.admissions), 'turns': dict(rt.turns), 'diagnostics': dict(rt.diagnostics)})
            assert rt.consumer.generations['123'] == before, 'older output bootstrap must not invalidate newer user work'
            assert ('123', '10') not in rt.admissions
    finally:
        release.set()
        await rt.aclose()
        await bot.close()
