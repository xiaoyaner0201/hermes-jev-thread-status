"""Normal pinned host paths, synthetic transports; no compaction/summary provider."""
from copy import deepcopy
import os

import httpx
import pytest
import yaml

import test_cache_parity_fork
import test_fork_transport
from test_cache_parity_fork import bound, state
from thread_status.cache_fork import _bound_iteration
from thread_status.native_titles import NativeTitles, NativeRouteUnavailable

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
live = test_cache_parity_fork.live
protocol = test_fork_transport.protocol


def long_history():
    return [row for n in range(30) for row in (
        {'role': 'user', 'content': f'SYNTHETIC request {n} ' + ('old business evidence ' * 100).rstrip()},
        {'role': 'assistant', 'content': f'SYNTHETIC answer {n} ' + ('old business results ' * 100).rstrip()})]


def enable_summaries(config, path):
    config['compression'] = {'enabled': True, 'threshold_tokens': 5000, 'threshold': .5,
                             'micro_compact': True, 'idle_compact_after_seconds': 1,
                             'codex_responses_native': True}
    config['auxiliary']['compression'] = {'provider': 'custom:compression', 'model': 'codex/synthetic-model'}
    config['custom_providers'].append({'name': 'compression', 'base_url': 'https://compression.invalid/v1',
                                     'api_key': 'SYNTHETIC-COMPRESSION', 'api_mode': 'chat_completions'})
    path.write_text(yaml.safe_dump(config))


@pytest.mark.asyncio
async def test_each_protocol_long_prefix_positive_has_no_compaction(protocol, monkeypatch):
    parent, titles, captured, _, config, path = protocol
    from agent.background_review import build_cache_parity_fork
    forks = []

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        forks.append(result[0])
        # Make ordinary start/idle gates eligible if the plugin fails to fence them.
        result[0]._review_defer_compaction_before_first_response = False
        result[0]._last_activity_ts = 1
        return result

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    enable_summaries(config, path)
    titles = NativeTitles(titles.db, None, titles.home)
    history = long_history()
    original = deepcopy(parent._session_messages)
    with bound(protocol, history) as context:
        assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
    assert len(captured) == len(forks) == 1
    fork = forks[0]
    assert fork.max_iterations == 1 and not fork.compression_enabled
    assert not fork.context_compressor._micro_compact_enabled
    assert not fork.codex_responses_native_compaction
    assert fork.context_compressor.compression_count == 0
    assert 'context_management' not in captured[0][1]
    assert not any('compression.invalid' in url for url, _, _ in captured)
    assert parent._session_messages == original
    if parent.api_mode == 'chat_completions':
        assert captured[0][1]['messages'][1:-1] == history


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['tool', 'overflow', 'payload', 'tier', 'output_cap', 'recoverable'])
async def test_no_auxiliary_or_rewritten_prefix_on_error(live, monkeypatch, failure):
    parent, titles, captured, response, config, path = live
    from agent.background_review import build_cache_parity_fork
    from agent.plugin_llm import PluginLlm
    from tools.registry import registry
    forks, forbidden, errors = [], [], []

    def trap(*args, **kwargs):
        forbidden.append(True)
        raise AssertionError('Auxiliary/tool dispatch is forbidden')

    monkeypatch.setattr(PluginLlm, 'acomplete', trap)
    monkeypatch.setattr('agent.auxiliary_client.call_llm', trap)
    monkeypatch.setattr(registry, 'dispatch', trap)

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        forks.append(result[0])
        return result

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    enable_summaries(config, path)
    titles = NativeTitles(titles.db, None, titles.home)
    response['tool'] = failure == 'tool'
    original_send = httpx.Client.send

    def send(client, request, **kwargs):
        if request.method != 'POST' or failure == 'tool' or errors:
            return original_send(client, request, **kwargs)
        errors.append(str(request.url))
        status, text = {
            'overflow': (400, 'SYNTHETIC maximum context length exceeded: context_length_exceeded'),
            'payload': (413, 'SYNTHETIC request entity too large'),
            'tier': (429, 'Extra usage is required for long context requests'),
            'output_cap': (400, 'max_tokens (100000) exceeds model maximum output tokens (4096)'),
            'recoverable': (503, 'SYNTHETIC temporary service unavailable'),
        }[failure]
        return httpx.Response(status, json={'error': {'message': text, 'type': 'synthetic'}}, request=request)

    monkeypatch.setattr(httpx.Client, 'send', send)
    history = long_history()
    original = deepcopy(parent._session_messages)
    with bound(live, history) as context:
        try:
            await titles.generate('sid', None, state(), context)
        except (NativeRouteUnavailable, TimeoutError, ValueError):
            pass
    print('SYNTHETIC wire attempts:', failure, len(errors) + len(captured))
    assert len(forks) == 1 and not forbidden
    assert all(url == 'https://bound.invalid/v1/chat/completions' for url in errors)
    assert not any('compression.invalid' in url for url, _, _ in captured)
    for _, body, _ in captured:
        assert body['messages'][1:-1] == history  # no denial/recovery/summary prefix replay
        assert body.get('tools', []) == parent.tools
    assert parent._session_messages == original
    assert forks[0].context_compressor.compression_count == 0
    if failure == 'tool':
        assert len(captured) == 1


def test_forced_compaction_and_budget_summary_entrances_fail_closed(live):
    parent, *_ = live
    from agent.background_review import build_cache_parity_fork
    fork, _, _ = build_cache_parity_fork(parent, {}, max_iterations=1, write_origin='thread_status_title')
    try:
        _bound_iteration(fork)
        fork.compression_enabled = True  # A caller bypassing the policy flag still cannot summarize.
        for call in (
            lambda: fork._compress_context(long_history(), 'system', force=True, bypass_cooldown=True),
            lambda: fork.context_compressor.compress(long_history(), 'system'),
            lambda: fork._handle_max_iterations(long_history(), 1),
        ):
            with pytest.raises(NativeRouteUnavailable, match='compaction_forbidden'):
                call()
        assert fork.context_compressor.compression_count == 0
    finally:
        fork.session_id = ''
        fork.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('tool_response', [False, True])
async def test_real_refresh_and_resource_cleanup_with_bounded_output(live, monkeypatch, tool_response):
    parent, titles, captured, response, *_ = live
    from agent.background_review import build_cache_parity_fork
    from tools.mcp_tool_agent import refresh_agent_mcp_tools
    from tools.registry import registry
    from run_agent import AIAgent
    parent.tools = registry.get_definitions({'terminal'}, quiet=True)
    parent.valid_tool_names = {'terminal'}
    before = deepcopy(parent.tools)
    forks, dispatches, cleanups = [], [], []

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        result = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations, write_origin=write_origin)
        forks.append(result[0])
        return result

    real_cleanup = AIAgent._close_task_resources

    def cleanup(agent, task_id):
        if agent is not parent:
            cleanups.append(task_id)
            assert task_id != parent.session_id
        return real_cleanup(agent, task_id)

    monkeypatch.setattr(AIAgent, '_close_task_resources', cleanup)
    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    monkeypatch.setattr(registry, 'dispatch', lambda *a, **k: dispatches.append(True))

    def refresh():
        assert refresh_agent_mcp_tools(forks[0], content_aware=True) == set()
        assert forks[0].valid_tool_names == set()
        assert forks[0].tools == before

    response['on_request'] = refresh
    response['tool'] = tool_response
    titles = NativeTitles(titles.db, None, titles.home)
    with bound(live) as context:
        if tool_response:
            with pytest.raises(NativeRouteUnavailable):
                await titles.generate('sid', None, state(), context)
        else:
            assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
    assert len(captured) == len(forks) == 1 and not dispatches and cleanups == ['']
    assert parent.tools == before and parent.valid_tool_names == {'terminal'}
    assert parent.client is not None and not parent.client.is_closed()
    assert parent._session_db.get_session('sid')['ended_at'] is None
