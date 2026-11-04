"""Real pinned AIAgent + host builder; only HTTP transport is synthetic, no sockets."""

from contextlib import contextmanager
from copy import deepcopy
import json
import os
import socket

import httpx
import pytest
import yaml

from thread_status.context_hooks import task_route
from thread_status.native_titles import NativeTitles, NativeRouteUnavailable, TitleSnapshot
from test_native_context_titles import host_context
from test_tail_titles import vocabulary

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')


@pytest.fixture
def live(tmp_path, monkeypatch, request):
    owner = getattr(request, 'param', 'https://bound.invalid/v1')
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    config = {'model': {'provider': 'custom:parent', 'default': 'codex/synthetic-model',
                        'context_length': 128000},
              'agent': {'api_max_retries': 0}, 'streaming': {'enabled': False},
              'auxiliary': {'background_review': {'enabled': False},
                            'title_generation': {'enabled': False, 'model_upgrade_enabled': False}},
              'custom_providers': [{'name': 'parent', 'base_url': owner,
                                    'session_affinity_header': 'x-synthetic-affinity',
                                    'api_mode': 'chat_completions', 'api_key': 'SYNTHETIC'}],
              'fallback_model': {'provider': 'custom:forbidden', 'model': 'forbidden'}}
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.safe_dump(config))
    captured = []
    response = {'text': '{"status":"NO_CHANGE","title":"Business [42] new topic"}', 'tool': False}

    def no_socket(*args, **kwargs):
        raise AssertionError('No network in fork tests')

    def send(client, request, **kwargs):
        if request.method != 'POST' or not request.url.path.endswith('/chat/completions'):
            return httpx.Response(200, json={'data': []}, request=request)
        body = json.loads(request.content)
        captured.append((str(request.url), body, dict(request.headers)))
        if response.get('on_request'):
            response['on_request']()
        message = {'role': 'assistant', 'content': response['text']}
        finish = 'stop'
        if response['tool']:
            response['tool'] = False
            message.update(content=None, tool_calls=[{'id': 'denied', 'type': 'function',
                'function': {'name': 'terminal', 'arguments': '{"command":"SYNTHETIC forbidden"}'}}])
            finish = 'tool_calls'
        payload = {'id': 'synthetic', 'object': 'chat.completion', 'created': 1,
                   'model': 'codex/synthetic-model',
                   'choices': [{'index': 0, 'message': message, 'finish_reason': finish}],
                   'usage': {'prompt_tokens': 100, 'completion_tokens': 12, 'total_tokens': 112,
                             'prompt_tokens_details': {'cached_tokens': 80}}}
        # Handle either host streaming policy without substituting the SDK or agent.
        if body.get('stream'):
            chunk = {**payload, 'object': 'chat.completion.chunk',
                     'choices': [{'index': 0, 'delta': message, 'finish_reason': finish}]}
            if message.get('tool_calls'):
                chunk['choices'][0]['delta']['tool_calls'][0]['index'] = 0
            data = 'data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n'
            return httpx.Response(200, content=data, headers={'content-type': 'text/event-stream'}, request=request)
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(socket.socket, 'connect', no_socket)
    monkeypatch.setattr(socket.socket, 'connect_ex', no_socket)
    monkeypatch.setattr(socket, 'getaddrinfo', no_socket)
    monkeypatch.setattr(httpx.Client, 'send', send)
    from run_agent import AIAgent
    from hermes_state import SessionDB
    parent = AIAgent(model='codex/synthetic-model', provider='custom:parent', base_url=owner,
                     api_key='SYNTHETIC', api_mode='chat_completions', quiet_mode=True,
                     skip_context_files=True, skip_memory=True, enabled_toolsets=['terminal'],
                     request_overrides={'extra_body': {'prompt_cache_key': 'synthetic-parent-explicit-cache-scope'}})
    parent.session_id = 'sid'
    parent._current_turn_id = 'turn'
    parent._current_task_id = 'task'
    parent._gateway_session_key = 'native-key'
    parent._cached_system_prompt = 'SYNTHETIC exact cached system prefix\nDo not mutate.'
    parent._session_messages = [{'role': 'user', 'content': 'Business [42] original request'},
                                {'role': 'assistant', 'content': 'SYNTHETIC complete stage'}]
    db = SessionDB(tmp_path / 'fixture-state.db')
    db.create_session('sid', source='discord', model=parent.model)
    db.set_auto_title('sid', 'Business [42]', source='derived')
    parent._session_db = db
    titles = NativeTitles(db, None, tmp_path)
    assert titles.available
    try:
        yield parent, titles, captured, response, config, path
    finally:
        titles.close()
        parent._session_db = None
        parent.close()
        db.close()


@contextmanager
def bound(live, history=None):
    parent, titles, *_ = live
    from agent.subagent_lifecycle import bind_subagent_parent
    with host_context(), bind_subagent_parent(parent):
        route = task_route(titles.home, 'sid', 'turn', 'task', history)
        assert route
        yield route[1]


def state():
    return {'base_title': 'Business [42]', 'request': {'text': 'rename task'}, 'events': []}


@pytest.mark.asyncio
async def test_real_fork_bound_route_prefix_cache_scope_usage_and_no_transcript(live, monkeypatch):
    parent, titles, captured, _, config, path = live
    from agent.prompt_cache_scope import resolve_prompt_cache_scope_safe
    from agent.background_review import build_cache_parity_fork
    forks = []

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        assert agent is parent and task_cfg == {} and max_iterations == 1
        assert write_origin == 'thread_status_title'
        fork, rt, routed = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations,
                                                 write_origin=write_origin)
        forks.append((fork, resolve_prompt_cache_scope_safe(fork), deepcopy(fork.tools)))
        return fork, rt, routed

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    # Verify ABIs and capture the wrapped REAL builder, not a fake fork.
    titles = NativeTitles(titles.db, None, titles.home)
    history = deepcopy(parent._session_messages)

    # Warm/capture the parent's own prefix through its actual SDK transport. The
    # warm request ends with a user; the fork replays the completed snapshot only.
    parent._memory_nudge_interval = parent._skill_nudge_interval = 0
    parent.run_conversation('SYNTHETIC warm probe', conversation_history=deepcopy(history))
    warm = captured[-1]
    parent._current_turn_id, parent._current_task_id = 'turn', 'task'
    original = deepcopy(parent._session_messages)
    db = titles.db
    before = db._conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0]
    config['model'] = {'provider': 'custom:forbidden', 'default': 'forbidden'}

    config['auxiliary']['background_review'].update(provider='custom:forbidden', model='forbidden')
    path.write_text(yaml.safe_dump(config))
    with bound(live, history) as context:
        title = await titles.generate('sid', TitleSnapshot('Business [42]', 'derived'), state(), context)
    assert title == 'Business [42] new topic'
    assert len(forks) == 1
    fork, scope, tools = forks[0]
    request = captured[-1]
    assert request[0] == warm[0] == 'https://bound.invalid/v1/chat/completions'
    assert fork.provider == parent.provider == 'custom:parent'
    assert request[1]['tools'] == warm[1]['tools'] == tools == parent.tools
    assert request[1]['messages'][:-1] == warm[1]['messages'][:-1]
    assert request[1]['messages'][1:-1] == history
    assert request[1]['messages'][-1]['role'] == 'user'
    assert 'additionalProperties' in request[1]['messages'][-1]['content']
    assert scope == resolve_prompt_cache_scope_safe(parent)
    assert request[1]['prompt_cache_key'] == warm[1]['prompt_cache_key']
    assert request[1]['prompt_cache_key']
    assert request[2]['x-synthetic-affinity'] == warm[2]['x-synthetic-affinity']
    assert parent._session_messages == original
    assert fork._persist_disabled and fork._session_db is None
    assert db._conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0] == before
    assert db._conn.execute('SELECT COUNT(*) FROM session_model_usage').fetchone()[0] >= 1
    assert fork.client is None


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['generate', 'assess'])
async def test_real_fork_combined_or_generation(live, operation):
    _, titles, captured, response, *_ = live
    response['text'] = '{"status":"s0","title":"Business [42] new topic"}' if operation == 'assess' else response['text']
    with bound(live) as context:
        if operation == 'generate':
            assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
        else:
            assert await titles.assess('sid', state(), context, vocabulary().route('assistant_message').candidates,
                                       True) == ('s0', 'Business [42] new topic')
    assert len(captured) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['missing', 'gone', 'session', 'turn', 'task', 'key', 'detached', 'child', 'delegated'])
async def test_parent_revalidation_zero_requests(live, case):
    parent, titles, captured, *_ = live
    from contextvars import copy_context
    with bound(live) as context:
        if case == 'missing':
            context = copy_context()
        elif case == 'gone':
            from thread_status.context_hooks import FORK_BINDING
            from dataclasses import replace
            binding = context.get(FORK_BINDING)
            context.run(FORK_BINDING.set, replace(binding, agent_ref=lambda: None))
        elif case == 'delegated':
            from agent.delegation_context import delegated_child_context
            with delegated_child_context('sid'):
                context = copy_context()  # no authorized binding in this new context
        else:
            attr = {'session': 'session_id', 'turn': '_current_turn_id', 'task': '_current_task_id',
                    'key': '_gateway_session_key', 'detached': '_persist_disabled', 'child': '_parent_session_id'}[case]
            setattr(parent, attr, True if case == 'detached' else 'different')
        with pytest.raises(NativeRouteUnavailable):
            await titles.generate('sid', None, state(), context)
    assert not captured


@pytest.mark.asyncio
async def test_post_llm_snapshot_is_copied_once_then_trimmed_verbatim(live, monkeypatch):
    from collections import Counter
    import logging
    from thread_status.context_hooks import ContextHooks, FORK_BINDING
    from agent.turn_finalizer import _apply_output_hooks
    parent, titles, captured, *_ = live
    history = deepcopy(parent._session_messages)
    history.extend([{'role': 'user', 'content': 'unfinished next turn'},
                    {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'unresolved'}]}])
    expected = deepcopy(history[:2])
    routes = []

    class Hooks(ContextHooks):
        home = titles.home
        diagnostics = Counter()

        def post(self, fn, route, *args):
            routes.append(route)

    hooks = Hooks()

    def invoke(name, logger, **kwargs):
        if name == 'post_llm_call':
            hooks.assistant(**kwargs)
        return []

    monkeypatch.setattr('agent.turn_finalizer._invoke_hook_safely', invoke)
    with bound(live):
        _apply_output_hooks(parent, 'SYNTHETIC final evidence', logging.getLogger('snapshot'),
                            platform='discord', effective_task_id='task', turn_id='turn',
                            original_user_message='request', messages=history)
    assert len(routes) == 1
    context = routes[0][1]
    snapshot = context.get(FORK_BINDING).history
    history[0]['content'] = 'mutated callback list'
    parent._session_messages[0]['content'] = 'mutated live list'
    assert snapshot[:2] == expected
    # Revalidation must not copy the entire transcript on the gateway loop.
    monkeypatch.setattr('thread_status.context_hooks.deepcopy', lambda _: pytest.fail('snapshot recopied'))
    assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
    assert captured[0][1]['messages'][1:-1] == expected
    assert captured[0][1]['messages'][-1]['role'] == 'user'
