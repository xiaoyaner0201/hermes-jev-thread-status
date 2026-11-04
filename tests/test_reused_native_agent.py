"""Same real AIAgent, native turn facade/worker hooks, counted Jev HTTP fixtures.

No bind_subagent_parent calls or host monkeypatches. Gateway process/cache reuse is
also exercised by test_gateway_smoke[reuse]; this test proves semantic consumption.
"""
import asyncio
import json
import os
import threading
from types import SimpleNamespace

import httpx
import pytest
import yaml

from thread_status.jev import JevClient
import test_host_native
from test_native_context_titles import boot
from rename_clock import Clock

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='frozen host required')
native = test_host_native.native


@pytest.mark.asyncio
async def test_same_native_agent_two_turns_tool_and_final_reach_jev(native):
    _, runtime, home = native
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
    from gateway.run import GatewayRunner
    from gateway.session import SessionSource, SessionContext
    from gateway.config import Platform
    from gateway.session_context import clear_session_vars
    from gateway.run_inbound_consumer import run_post_admission_hook
    from run_agent import AIAgent

    classified = [threading.Event(), threading.Event()]
    second_phase = []
    def reply(record):
        messages = record['body'].get('messages', [])
        latest = max((i for i, m in enumerate(messages) if m.get('role') == 'user'), default=-1)
        turn = 1 if latest >= 0 and 'SECOND' in str(messages[latest].get('content')) else 0
        if not any(m.get('role') == 'tool' for m in messages[latest + 1:]):
            return ToolCall('terminal', {'command': "printf 'SYNTHETIC real reused tool'"})
        assert classified[turn].wait(10), 'real tool event never reached semantic classifier'
        return Text('SYNTHETIC complete final ' + str(turn))

    provider = FakeLLMServer(script=reply, aux=lambda _: Text('SYNTHETIC unused title'), api_key='SYNTHETIC-ONLY')
    provider.start()
    agent = bot = None
    try:
        cfg_path = home / 'config.yaml'
        cfg = yaml.safe_load(cfg_path.read_text())
        cfg.update(model={'provider': 'custom:synthetic', 'default': 'codex/synthetic-model', 'base_url': provider.base_url,
                          'api_mode': 'chat_completions'},
                   custom_providers=[{'name': 'synthetic', 'base_url': provider.base_url, 'api_key': 'SYNTHETIC-ONLY',
                                      'api_mode': 'chat_completions'}], fallback_model=None,
                   auxiliary={'title_generation': {'enabled': False, 'model_upgrade_enabled': False}},
                   agent={'api_max_retries': 0}, telemetry={'shared_metrics': {'enabled': False}})
        cfg_path.write_text(yaml.safe_dump(cfg))
        bot, peer = await boot(runtime)
        clock = Clock()
        clock.now = runtime.consumer.clock()
        runtime.consumer.clock, runtime.consumer.sleep = clock, clock.sleep
        # Exercise the loaded plugin's namespace, not a separately imported class.
        from thread_status.config import parse
        cfg = parse({'triggers': {'tool_message': True, 'assistant_message': True}, 'prefixes': [
            {'display': '[tool]', 'description': 'tool completed, task running', 'triggers': {'tool_message': 'jev'}},
            {'display': '[final]', 'description': 'task final', 'triggers': {'assistant_message': 'jev'}}]})
        runtime.consumer.configure(cfg)
        runtime.consumer.coalesce = 0
        calls = []
        async def jev_response(request):
            state = json.loads(request.content)['state']
            calls.append(state)
            if state['event'] == 'tool_message':
                turn = 1 if 'SECOND' in str(state['request']) else 0
                classified[turn].set()
            if 'SECOND' in str(state['request']):
                second_phase.append(state['event'])
            return httpx.Response(200, json={'model': 'SYNTHETIC-Jev', 'usage': {}, 'answers': {
                'status': {'type': 'choice', 'choice': 's0', 'confidence': .99},
                'complete': {'type': 'noul', 'noul': .99}, 'close': {'type': 'noul', 'noul': 0}}})
        runtime.consumer.jev = JevClient('SYNTHETIC', transport=httpx.MockTransport(jev_response))
        agent = await asyncio.to_thread(AIAgent, provider='custom:synthetic', base_url=provider.base_url,
            api_key='SYNTHETIC-ONLY', model='codex/synthetic-model', api_mode='chat_completions',
            max_iterations=3, enabled_toolsets=['terminal'], session_db=runtime.session_db,
            session_id='real-reuse', gateway_session_key='native-key', platform='discord', quiet_mode=True,
            fallback_model=None, skip_context_files=True)
        same_agent = agent
        history = []
        for index, text in enumerate(('SYNTHETIC FIRST request', 'SYNTHETIC SECOND request')):
            source = SessionSource(platform=Platform.DISCORD, chat_id='123', thread_id='123', chat_type='thread',
                scope_id='456', parent_chat_id='789', user_id='42', message_id=str(20 + index))
            context = SessionContext(source, [Platform.DISCORD], {}, session_key='native-key')
            tokens = GatewayRunner._set_session_env(SimpleNamespace(adapters={}), context)
            try:
                await run_post_admission_hook(SimpleNamespace(config=SimpleNamespace(multiplex_profiles=False)),
                    SimpleNamespace(message_id=source.message_id, text=text), source, 'native-key')
                await asyncio.sleep(0)
                await asyncio.gather(*runtime.jobs)
                result = await asyncio.to_thread(agent.run_conversation, text, conversation_history=history)
                assert not result.get('failed'), result.get('final_response')
                history = result['messages']
            finally:
                clear_session_vars(tokens)
            await runtime.consumer.drain()
            assert agent is same_agent
        assert second_phase == ['tool_message', 'assistant_message'], calls
        assert len(calls) == 4, calls
        assert runtime.diagnostics['native_reused_agent_turn'] >= 1
        assert runtime.diagnostics['native_empty_raw_id_bound'] >= 1
        assert runtime.consumer.rename_report()['pending_count'] == 1
        await clock.advance(600)
        assert peer.view.name.startswith('[final] ')
        assert not runtime.store.candidates()
    finally:
        if agent is not None:
            await asyncio.to_thread(agent.close)
        if bot is not None:
            await runtime.aclose()
            await bot.close()
        provider.stop()
        if provider._thread:
            provider._thread.join(timeout=5)
