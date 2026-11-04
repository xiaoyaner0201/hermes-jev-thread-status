"""Pinned cache-layout regression: real agents/builder/SDK, synthetic HTTP only."""
from copy import deepcopy
from importlib import import_module
import os
from types import FunctionType

import httpx
import pytest
import yaml

import test_cache_parity_fork
import test_fork_transport
from test_cache_parity_fork import bound, state
from thread_status.native_titles import NativeTitles, NativeRouteUnavailable

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
live = test_cache_parity_fork.live
protocol = test_fork_transport.protocol


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['anthropic_messages'], indirect=True)
@pytest.mark.parametrize('static', ['built', 'none', 'none_unmemoized', 'empty'])
@pytest.mark.parametrize('config_drift', ['unchanged', 'ttl', 'off'])
async def test_warm_parent_system_blocks_are_inherited(protocol, monkeypatch, static, config_drift):
    from agent.background_review import build_cache_parity_fork
    from tools.registry import registry
    parent, titles, captured, _, config, path = protocol
    parent.model = 'claude-opus-5-5'
    parent._use_prompt_caching, parent._use_native_cache_layout = parent._anthropic_prompt_cache_policy()
    assert parent._use_prompt_caching and parent._use_native_cache_layout
    original_send = httpx.Client.send

    def send(client, request, **kwargs):
        if request.url.path == '/api/show':
            # Unknown-model metadata probe, not a title inference request.
            return httpx.Response(200, json={}, request=request)
        return original_send(client, request, **kwargs)

    monkeypatch.setattr(httpx.Client, 'send', send)
    # A real tool-bearing parent has a larger stable coding tier. The title
    # fork advertises these tools but denies dispatch, narrowing its rebuild.
    parent.enabled_toolsets = ['terminal']
    parent.tools = registry.get_definitions({'terminal'}, quiet=True)
    parent.valid_tool_names = {'terminal'}
    parent._memory_nudge_interval = parent._skill_nudge_interval = 0
    parent._cached_system_prompt = parent._build_system_prompt('SYNTHETIC context tier')
    assert parent._cached_system_prompt_static
    if static != 'built':
        parent._cached_system_prompt_static = '' if static == 'empty' else None
        parent._static_rebuild_failed_for = parent._cached_system_prompt
    history = [row for n in range(30) for row in (
        {'role': 'user', 'content': f'SYNTHETIC history request {n}'},
        {'role': 'assistant', 'content': f'SYNTHETIC history answer {n}'})]
    parent.run_conversation('SYNTHETIC warm request', conversation_history=deepcopy(history))
    assert len(captured) == 1
    warm = deepcopy(captured[0][1])
    assert len(warm['system']) == (2 if static == 'built' else 1)
    assert all('cache_control' in block for block in warm['system'])
    original_messages = deepcopy(parent._session_messages)
    # A parent may have no failed-rebuild memo. None must still mean "keep
    # the warmed single-block layout", not permission to reconstruct on fork.
    if static == 'none_unmemoized':
        del parent._static_rebuild_failed_for
    parent._current_turn_id, parent._current_task_id = 'turn', 'task'
    original_static = parent._cached_system_prompt_static
    original_memo = getattr(parent, '_static_rebuild_failed_for', None)
    policy_names = ('_use_prompt_caching', '_use_native_cache_layout', '_cache_ttl', '_cache_disabled')
    original_policy = tuple(getattr(parent, name) for name in policy_names)
    if config_drift != 'unchanged':
        config['prompt_caching'] = {'cache_ttl': '1h' if config_drift == 'ttl' else False}
        path.write_text(yaml.safe_dump(config))
    forks = []

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        forks.append(result[0])
        return result

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    titles = NativeTitles(titles.db, None, titles.home)
    captured.clear()
    with bound(protocol, history) as context:
        assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
    assert len(captured) == len(forks) == 1
    request = captured[0][1]
    assert request['tools'] == warm['tools']
    assert ''.join(block['text'] for block in request['system']) == ''.join(block['text'] for block in warm['system'])
    print('SYNTHETIC system block lengths:', [len(b['text']) for b in warm['system']],
          '->', [len(b['text']) for b in request['system']])
    assert request['system'] == warm['system']  # full text AND cache_control boundaries
    assert request['messages'][:-1] == warm['messages'][:-1]
    assert [m['role'] for m in request['messages'][:-1]] == [m['role'] for m in history]
    # Native cache markers are request-only; undecorating must recover the
    # entire captured parent snapshot, with no history edits or extra message.
    from agent.prompt_caching import strip_anthropic_cache_control
    assert strip_anthropic_cache_control(deepcopy(request['messages'][:-1])) == history
    assert request['messages'][-1]['role'] == 'user'
    assert parent._session_messages == original_messages
    assert parent._cached_system_prompt_static == original_static
    assert getattr(parent, '_static_rebuild_failed_for', None) == original_memo
    assert forks[0]._cached_system_prompt_static == original_static
    assert forks[0]._static_rebuild_failed_for == parent._cached_system_prompt
    assert tuple(getattr(forks[0], name) for name in policy_names) == original_policy
    assert tuple(getattr(parent, name) for name in policy_names) == original_policy


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['prompt', 'missing_prompt', 'missing_static', 'nonprefix', 'invalid_static',
                                  'none_prompt', 'empty_prompt', 'missing_policy'])
async def test_unproven_system_split_fails_before_request(live, monkeypatch, drift):
    from agent.background_review import build_cache_parity_fork
    parent, titles, captured, *_ = live
    forks = []
    if drift == 'missing_prompt':
        del parent._cached_system_prompt
    elif drift == 'missing_static':
        del parent._cached_system_prompt_static
    elif drift == 'nonprefix':
        parent._cached_system_prompt_static = 'SYNTHETIC not a prefix'
    elif drift == 'invalid_static':
        parent._cached_system_prompt_static = 42
    elif drift == 'none_prompt':
        parent._cached_system_prompt = None
    elif drift == 'empty_prompt':
        parent._cached_system_prompt = ''
    elif drift == 'missing_policy':
        del parent._cache_ttl

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        forks.append(result[0])
        if drift == 'prompt':
            result[0]._cached_system_prompt += ' SYNTHETIC changed'
        return result

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    titles = NativeTitles(titles.db, None, titles.home)
    with bound(live) as context:
        with pytest.raises(NativeRouteUnavailable):
            await titles.generate('sid', None, state(), context)
    assert not captured
    assert all(fork.client is None for fork in forks)


@pytest.mark.parametrize('module, function, attribute', [
    ('agent.system_prompt', 'reconstruct_static_prefix', name) for name in (
        '_cached_system_prompt', '_cached_system_prompt_static', '_static_rebuild_failed_for', '_use_prompt_caching')
] + [
    ('agent.agent_init', '_init_prompt_cache_config', name) for name in (
        '_use_prompt_caching', '_use_native_cache_layout', '_cache_ttl', '_cache_disabled')
] + [
    (module, function, name)
    for module, function in (('agent.turn_request_assembly', 'assemble_api_request'),
                             ('agent.conversation_loop', '_redecorate_prompt_cache_for_provider'))
    for name in ('_cached_system_prompt_static', '_use_prompt_caching', '_use_native_cache_layout', '_cache_ttl')
])
def test_cache_attribute_rename_disables_titles(live, monkeypatch, module, function, attribute):
    module = import_module(module)
    _, titles, captured, *_ = live
    original = getattr(module, function)
    # Simulate a host upgrade retaining the signature while renaming state.
    code = original.__code__.replace(
        co_names=tuple('renamed_cache_state' if name == attribute else name for name in original.__code__.co_names),
        co_consts=tuple('renamed_cache_state' if value == attribute else value for value in original.__code__.co_consts))
    changed = FunctionType(code, original.__globals__, original.__name__, original.__defaults__)
    changed.__kwdefaults__ = original.__kwdefaults__
    monkeypatch.setattr(module, function, changed)
    service = NativeTitles(titles.db, None, titles.home)
    assert not service.available and not service.forks.available
    assert not captured


@pytest.mark.parametrize('attribute', ['_cached_system_prompt', '_cached_system_prompt_static'])
def test_missing_host_session_attribute_disables_titles(live, monkeypatch, attribute):
    from agent.agent_init import _SESSION_STATE
    _, titles, captured, *_ = live
    monkeypatch.delitem(_SESSION_STATE, attribute)
    service = NativeTitles(titles.db, None, titles.home)
    assert not service.available and not service.forks.available
    assert not captured
