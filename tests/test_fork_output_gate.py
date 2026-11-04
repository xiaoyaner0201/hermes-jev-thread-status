"""F8 real host/SDK output gates; all wire data and credentials are synthetic."""
from copy import deepcopy
import json
import os

import httpx
import pytest

import test_cache_parity_fork
import test_fork_transport
from test_cache_parity_fork import bound, state
from thread_status.native_titles import NativeTitles, NativeRouteUnavailable

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
live = test_cache_parity_fork.live
protocol = test_fork_transport.protocol
TEXT = test_fork_transport.TEXT


def output_response(request, mode, tool, truncated):
    """Actual SDK envelopes/events, including valid JSON in truncated TEXT."""
    body = json.loads(request.content)
    if mode == 'chat_completions':
        message = {'role': 'assistant', 'content': TEXT}
        if tool:
            message.update(content=None, tool_calls=[{'id': 'denied', 'type': 'function',
                'function': {'name': 'terminal', 'arguments': '{"command":"SYNTHETIC"}'}}])
        finish = 'length' if truncated else 'tool_calls'
        payload = {'id': 'synthetic', 'object': 'chat.completion', 'created': 1,
                   'model': 'codex/synthetic-model',
                   'choices': [{'index': 0, 'message': message, 'finish_reason': finish}],
                   'usage': {'prompt_tokens': 100, 'completion_tokens': 12, 'total_tokens': 112}}
        if body.get('stream'):
            if tool:
                message['tool_calls'][0]['index'] = 0
            payload.update(object='chat.completion.chunk',
                           choices=[{'index': 0, 'delta': message, 'finish_reason': finish}])
            content = 'data: ' + json.dumps(payload) + '\n\ndata: [DONE]\n\n'
            return httpx.Response(200, content=content, headers={'content-type': 'text/event-stream'}, request=request)
    elif mode == 'anthropic_messages':
        block = ({'type': 'tool_use', 'id': 'denied', 'name': 'terminal', 'input': {'command': 'SYNTHETIC'}}
                 if tool else {'type': 'text', 'text': TEXT})
        finish = 'max_tokens' if truncated else 'tool_use'
        payload = {'id': 'synthetic', 'type': 'message', 'role': 'assistant',
                   'model': 'codex/synthetic-model', 'content': [block],
                   'stop_reason': finish, 'stop_sequence': None,
                   'usage': {'input_tokens': 100, 'output_tokens': 12}}
        if body.get('stream'):
            start = {**block, 'input': {}} if tool else {**block, 'text': ''}
            delta = ({'type': 'input_json_delta', 'partial_json': json.dumps(block['input'])}
                     if tool else {'type': 'text_delta', 'text': TEXT})
            events = [
                {'type': 'message_start', 'message': {**payload, 'content': [], 'stop_reason': None}},
                {'type': 'content_block_start', 'index': 0, 'content_block': start},
                {'type': 'content_block_delta', 'index': 0, 'delta': delta},
                {'type': 'content_block_stop', 'index': 0},
                {'type': 'message_delta', 'delta': {'stop_reason': finish, 'stop_sequence': None},
                 'usage': {'output_tokens': 12}}, {'type': 'message_stop'}]
    else:
        item = ({'type': 'function_call', 'id': 'fc-denied', 'call_id': 'denied', 'name': 'terminal',
                 'arguments': '{"command":"SYNTHETIC"}', 'status': 'incomplete' if truncated else 'completed'}
                if tool else {'type': 'message', 'id': 'synthetic-message', 'role': 'assistant',
                              'status': 'incomplete',
                              'content': [{'type': 'output_text', 'text': TEXT, 'annotations': []}]})
        shell = {'id': 'synthetic', 'object': 'response', 'created_at': 1,
                 'model': 'codex/synthetic-model', 'status': 'in_progress', 'output': []}
        payload = {**shell, 'status': 'incomplete' if truncated else 'completed', 'output': [item],
                   'incomplete_details': {'reason': 'max_output_tokens'} if truncated else None,
                   'usage': {'input_tokens': 100, 'output_tokens': 12, 'total_tokens': 112}}
        events = [{'type': 'response.created', 'response': shell},
                  {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
                  {'type': 'response.incomplete' if truncated else 'response.completed', 'response': payload}]
    if mode != 'chat_completions' and body.get('stream'):
        content = ''.join('event: ' + row['type'] + '\ndata: ' + json.dumps(row) + '\n\n' for row in events)
        return httpx.Response(200, content=content, headers={'content-type': 'text/event-stream'}, request=request)
    return httpx.Response(200, json=payload, request=request)


@pytest.mark.asyncio
@pytest.mark.parametrize('streaming', [False, True])
@pytest.mark.parametrize('kind', ['tool', 'truncated_tool', 'truncated_text'])
async def test_protocol_output_is_terminal_before_recovery(protocol, monkeypatch, streaming, kind):
    parent, titles, captured, *_ = protocol
    from agent.background_review import build_cache_parity_fork
    from thread_status.cache_fork import _bound_iteration
    from tools.registry import registry
    parent.tools = registry.get_definitions({'terminal'}, quiet=True)
    parent.valid_tool_names = {'terminal'}
    forks, forbidden, clients, gates = [], [], [], []

    def bounded(fork):
        gate = _bound_iteration(fork)
        gates.append(gate)
        return gate

    monkeypatch.setattr('thread_status.cache_fork._bound_iteration', bounded)

    def trap(*args, **kwargs):
        forbidden.append(True)
        raise AssertionError('No tool, auxiliary or truncation recovery entrance permitted')

    for target in ('agent.auxiliary_client.call_llm', 'agent.turn_response_check.recover_from_truncation'):
        monkeypatch.setattr(target, trap)
    monkeypatch.setattr(registry, 'dispatch', trap)

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        result[0]._disable_streaming = not streaming
        method = ('_create_request_anthropic_client' if parent.api_mode == 'anthropic_messages'
                  else '_create_request_openai_client')
        create = getattr(result[0], method)

        def observe(*args, **kwargs):
            client = create(*args, **kwargs)
            clients.append(client)
            return client

        setattr(result[0], method, observe)
        forks.append(result[0])
        return result

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    original_send = httpx.Client.send

    def send(client, request, **kwargs):
        if request.method != 'POST':
            return original_send(client, request, **kwargs)
        captured.append((str(request.url), json.loads(request.content), dict(request.headers)))
        return output_response(request, parent.api_mode, kind != 'truncated_text', kind != 'tool')

    monkeypatch.setattr(httpx.Client, 'send', send)
    titles = NativeTitles(titles.db, None, titles.home)
    before = deepcopy(parent._session_messages)
    parent_calls = (parent._interruptible_api_call, parent._interruptible_streaming_api_call)
    client_attr = '_anthropic_client' if parent.api_mode == 'anthropic_messages' else 'client'
    parent_client = getattr(parent, client_attr)
    with bound(protocol) as context:
        with pytest.raises(NativeRouteUnavailable):
            await titles.generate('sid', None, state(), context)
    assert len(captured) == len(forks) == 1 and not forbidden
    assert len(gates) == 1 and gates[0].rejected
    # Codex always uses its streaming runner, including the nonstream facade.
    assert bool(captured[0][1].get('stream')) == (streaming or parent.api_mode == 'codex_responses')
    assert forks[0].max_iterations == 1 and not forks[0].compression_enabled
    assert forks[0].session_api_calls == 1
    assert forks[0].session_prompt_tokens == 100 and forks[0].session_completion_tokens == 12
    assert titles.db._conn.execute('SELECT COUNT(*) FROM session_model_usage').fetchone()[0] == 1
    assert parent._session_messages == before
    assert (parent._interruptible_api_call, parent._interruptible_streaming_api_call) == parent_calls
    assert forks[0].client is None and clients and all(client.is_closed() for client in clients)
    assert getattr(parent, client_attr) is parent_client and not parent_client.is_closed()


@pytest.mark.parametrize('target', [
    'run_agent.AIAgent._interruptible_api_call',
    'run_agent.AIAgent._interruptible_streaming_api_call',
    'agent.chat_completion_helpers.interruptible_api_call',
    'agent.chat_completion_helpers.interruptible_streaming_api_call',
    'agent.turn_truncation.normalize_response_for_agent',
    'agent.turn_usage.record_response_usage',
    'agent.conversation_loop._run_api_retry_loop',
    'agent.turn_api_call.handle_api_interrupt',
])
def test_output_gate_seam_drift_disables_native_titles(live, monkeypatch, target):
    _, titles, captured, *_ = live
    monkeypatch.setattr(target, lambda: None)
    service = NativeTitles(titles.db, None, titles.home)
    assert not service.available and not service.forks.available
    assert not captured
