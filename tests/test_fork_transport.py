"""Real SDK request-local auth checks. Every value/response here is SYNTHETIC."""
import json
import os

import httpx
import pytest
import yaml

import test_cache_parity_fork
from test_cache_parity_fork import bound, state
from thread_status.native_titles import NativeTitles, NativeRouteUnavailable

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
live = test_cache_parity_fork.live
TEXT = '{"status":"NO_CHANGE","title":"Business [42] new topic"}'


@pytest.fixture(params=['chat_completions', 'codex_responses', 'anthropic_messages', 'anthropic_bearer'])
def protocol(live, request, monkeypatch):
    from run_agent import AIAgent
    old, titles, captured, _, config, path = live
    mode = 'anthropic_messages' if request.param == 'anthropic_bearer' else request.param
    base = 'https://api.minimax.io/anthropic' if request.param == 'anthropic_bearer' else old.base_url
    config['custom_providers'][0]['base_url'] = base
    config['custom_providers'][0]['api_mode'] = mode
    config['custom_providers'][0]['extra_headers'] = {'X-Synthetic-Proxy-Auth': 'SYNTHETIC-PROXY'}
    path.write_text(yaml.safe_dump(config))
    parent = AIAgent(model=old.model, provider=old.provider, base_url=base,
                     api_key='SYNTHETIC', api_mode=mode, quiet_mode=True,
                     skip_context_files=True, skip_memory=True, enabled_toolsets=[])
    for name in ('session_id', '_current_turn_id', '_current_task_id', '_gateway_session_key',
                 '_cached_system_prompt', '_session_messages'):
        setattr(parent, name, getattr(old, name))
    parent._session_db = titles.db
    original_send = httpx.Client.send

    def send(client, req, **kw):
        if mode == 'chat_completions' or req.method != 'POST':
            return original_send(client, req, **kw)
        body = json.loads(req.content)
        captured.append((str(req.url), body, dict(req.headers)))
        if mode == 'anthropic_messages':
            payload = {'id': 'synthetic', 'type': 'message', 'role': 'assistant',
                       'model': parent.model, 'content': [{'type': 'text', 'text': TEXT}],
                       'stop_reason': 'end_turn', 'stop_sequence': None,
                       'usage': {'input_tokens': 100, 'output_tokens': 12}}
            if body.get('stream'):
                events = [
                    {'type': 'message_start', 'message': {**payload, 'content': [], 'stop_reason': None}},
                    {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
                    {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': TEXT}},
                    {'type': 'content_block_stop', 'index': 0},
                    {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn', 'stop_sequence': None},
                     'usage': {'output_tokens': 12}}, {'type': 'message_stop'}]
            else:
                return httpx.Response(200, json=payload, request=req)
        else:
            item = {'type': 'message', 'id': 'synthetic-message', 'role': 'assistant', 'status': 'completed',
                    'content': [{'type': 'output_text', 'text': TEXT, 'annotations': []}]}
            shell = {'id': 'synthetic', 'object': 'response', 'created_at': 1,
                     'model': parent.model, 'status': 'in_progress', 'output': []}
            payload = {**shell, 'status': 'completed', 'output': [item],
                       'usage': {'input_tokens': 100, 'output_tokens': 12, 'total_tokens': 112}}
            events = [{'type': 'response.created', 'response': shell},
                      {'type': 'response.output_text.delta', 'output_index': 0, 'content_index': 0,
                       'item_id': item['id'], 'delta': TEXT},
                      {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
                      {'type': 'response.completed', 'response': payload}]
            if not body.get('stream'):
                return httpx.Response(200, json=payload, request=req)
        content = ''.join('event: ' + row['type'] + '\ndata: ' + json.dumps(row) + '\n\n' for row in events)
        return httpx.Response(200, content=content, headers={'content-type': 'text/event-stream'}, request=req)

    monkeypatch.setattr(httpx.Client, 'send', send)
    try:
        yield (parent, titles, captured, {}, config, path)
    finally:
        parent._session_db = None
        parent.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['', 'builder', 'request_client'])
async def test_protocol_auth_ownership_before_dispatch(protocol, monkeypatch, drift):
    parent, titles, captured, _, config, path = protocol
    from agent.background_review import build_cache_parity_fork
    from agent.plugin_llm import PluginLlm
    forbidden = []
    monkeypatch.setattr(PluginLlm, 'acomplete', lambda *a, **k: forbidden.append(True))
    parent.run_conversation('SYNTHETIC warm request', conversation_history=[])
    assert captured
    assert captured[-1][2]['x-synthetic-proxy-auth'] == 'SYNTHETIC-PROXY'
    if parent.api_mode == 'anthropic_messages':
        if 'minimax.io' in parent.base_url:
            assert captured[-1][2]['authorization'] == 'Bearer SYNTHETIC'
            assert 'x-api-key' not in captured[-1][2]
        else:
            assert captured[-1][2]['x-api-key'] == 'SYNTHETIC'
            assert 'authorization' not in captured[-1][2]
    captured.clear()
    parent._current_turn_id, parent._current_task_id = 'turn', 'task'

    def change():
        config['custom_providers'][0]['extra_headers'] = {
            'Authorization': 'Bearer SYNTHETIC-DIFFERENT', 'X-Api-Key': 'SYNTHETIC-DIFFERENT'}
        path.write_text(yaml.safe_dump(config))

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        if drift == 'builder':
            change()
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        if drift == 'request_client':
            fork = result[0]
            method = ('_create_request_anthropic_client' if parent.api_mode == 'anthropic_messages'
                      else '_create_request_openai_client')
            original = getattr(fork, method)

            def create(*args, **kwargs):
                change()
                client = original(*args, **kwargs)
                # OpenAI request clients use stored kwargs, not config; exercise a
                # mutation at the same actual local-client seam explicitly.
                client._custom_headers['Authorization'] = 'Bearer SYNTHETIC-DIFFERENT'
                return client

            setattr(fork, method, create)
        return result

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    titles = NativeTitles(titles.db, None, titles.home)
    with bound(protocol) as context:
        if drift:
            with pytest.raises(NativeRouteUnavailable):
                await titles.generate('sid', None, state(), context)
            assert not captured
        else:
            assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
            assert len(captured) == 1
    assert not forbidden


@pytest.mark.asyncio
@pytest.mark.parametrize('dynamic', ['token_provider', 'request_hook', 'http_auth', 'unknown_sdk'])
async def test_unprovable_transport_is_rejected(live, monkeypatch, dynamic):
    parent, titles, captured, *_ = live
    calls = []
    if dynamic == 'token_provider':
        parent.client._api_key_provider = lambda: calls.append(True)
    elif dynamic == 'request_hook':
        parent.client._client.event_hooks['request'].append(lambda request: calls.append(True))
    elif dynamic == 'http_auth':
        parent.client._client.auth = httpx.BasicAuth('SYNTHETIC', 'SYNTHETIC')
    else:
        monkeypatch.setattr(parent.client, '__class__', type('UnknownSDK', (type(parent.client),), {}))
    with bound(live) as context:
        with pytest.raises(NativeRouteUnavailable):
            await titles.generate('sid', None, state(), context)
    assert not captured and not calls
