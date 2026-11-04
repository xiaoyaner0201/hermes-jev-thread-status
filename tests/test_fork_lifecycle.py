"""Bounded forks and shared-consumer progress with real host agents, fake HTTP."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import os
import threading

import pytest
import yaml

from thread_status.native_titles import NativeTitles, NativeRouteUnavailable
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
import test_cache_parity_fork
from test_cache_parity_fork import bound, state
from test_tail_titles import vocabulary

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
live = test_cache_parity_fork.live


async def until(predicate, seconds=3):
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(.005)


@pytest.mark.asyncio
async def test_real_tool_dispatch_denied_and_whitelist_cleared(live, monkeypatch):
    parent, titles, requests, response, *_ = live
    from tools.registry import registry
    from hermes_cli.plugins import _get_pre_tool_call_directive_details
    parent.tools = registry.get_definitions({'terminal'}, quiet=True)
    parent.valid_tool_names = {'terminal'}
    assert parent.tools[0]['function']['name'] == 'terminal'
    executed, cleared = [], []
    monkeypatch.setattr(registry, 'dispatch', lambda *a, **k: executed.append(True))
    original_clear = titles.forks.seams[4]

    def clear():
        original_clear()
        cleared.append(_get_pre_tool_call_directive_details('terminal', {}).action)

    seams = list(titles.forks.seams)
    seams[4] = clear
    titles.forks.seams = tuple(seams)
    response['tool'] = True
    before = deepcopy(parent._session_messages)
    with bound(live) as context:
        with pytest.raises(NativeRouteUnavailable):
            await titles.generate('sid', None, state(), context)
    assert not executed and cleared == [None]
    assert len(requests) == 1  # rejected output: no continuation or budget summary
    assert requests[0][1]['tools'] == parent.tools
    assert parent._session_messages == before
    assert titles.db._conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0] == 0
    usage = titles.db._conn.execute('SELECT * FROM session_model_usage').fetchall()
    assert usage


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['endpoint', 'account', 'transport', 'provider_model'])
async def test_real_config_drift_never_uses_new_route_or_plugin_llm(live, monkeypatch, drift):
    _, titles, requests, _, config, path = live
    from agent.plugin_llm import PluginLlm
    dispatches = []

    async def forbidden(*a, **k):
        dispatches.append(True)
        raise AssertionError('label-resolved dispatch forbidden')

    monkeypatch.setattr(PluginLlm, 'acomplete', forbidden)
    entry = config['custom_providers'][0]
    if drift == 'endpoint':
        entry['base_url'] = 'https://new.invalid/v1'
    elif drift == 'account':
        entry['api_key'] = 'SYNTHETIC-NEW-ACCOUNT'
    elif drift == 'transport':
        entry['api_mode'] = 'codex_responses'
    else:
        config['model'] = {'provider': 'custom:forbidden', 'default': 'different'}
    path.write_text(yaml.safe_dump(config))
    with bound(live) as context:
        assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
    assert len(requests) == 1 and not dispatches
    assert requests[0][0] == 'https://bound.invalid/v1/chat/completions'
    # Synthetic fixtures only: proves account as well as endpoint stayed bound.
    assert requests[0][2]['authorization'] == 'Bearer SYNTHETIC'


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch', ['routed', 'provider', 'base_url', 'api_mode', 'model', 'parent_turn'])
async def test_real_builder_result_route_guard_precedes_run(live, monkeypatch, mismatch):
    parent, titles, requests, *_ = live
    from agent.background_review import build_cache_parity_fork
    forks = []

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        fork, rt, routed = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations,
                                                 write_origin=write_origin)
        forks.append(fork)
        if mismatch == 'routed':
            routed = True
        elif mismatch == 'parent_turn':
            parent._current_turn_id = 'other'
        else:
            setattr(fork, mismatch, 'different')
        return fork, rt, routed

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    titles = NativeTitles(titles.db, None, titles.home)
    with bound(live) as context:
        with pytest.raises(NativeRouteUnavailable):
            await titles.generate('sid', None, state(), context)
    assert not requests and len(forks) == 1 and forks[0].client is None


def test_host_abi_disabled_on_signature_change(live, monkeypatch):
    _, titles, requests, *_ = live
    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', lambda agent: None)
    from thread_status.integration import Runtime
    from thread_status.operations import parse_operations
    runtime = Runtime(vocabulary(), parse_operations({}), titles.home / 'plugin_data' / 'discord-thread-status')
    assert not runtime.title_service.available
    assert runtime.diagnostics['native_fork_host_abi_unavailable'] == 1
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['deadline', 'new_revision', 'stop', 'unload'])
async def test_interrupt_join_drop_and_other_target_progress(live, setup, monkeypatch, reason):
    parent, titles, requests, response, *_ = live
    store, peer, scope = setup
    from thread_status.config import parse
    import thread_status.cache_fork as module
    monkeypatch.setattr(module, 'FORK_TIMEOUT', .8)
    entered, release = threading.Event(), threading.Event()
    interrupted, fork_threads = [], []

    def stalled_request():
        entered.set()
        assert release.wait(5), 'test failed to release synthetic transport'

    response['on_request'] = stalled_request
    seams = list(titles.forks.seams)
    real_interrupt = seams[2]

    def interrupt(fork, message=None, *, tool_reason=None):
        interrupted.append(fork)
        fork_threads.append(titles.forks.runs['sid'].thread)
        try:
            return real_interrupt(fork, message, tool_reason=tool_reason)
        finally:
            release.set()

    seams[2] = interrupt
    titles.forks.seams = tuple(seams)
    other_done = asyncio.Event()

    class Judge:
        async def decide(self, config, candidates, evidence):
            if evidence['visible_evidence']['text'] == 'other target':
                other_done.set()
            # No status choice; isolates the dropped title's PATCH assertion.
            return Decision('NO_CHANGE', False, False,
                            evidence['title_requested'] and evidence['visible_evidence']['text'] != 'other target')

        async def aclose(self):
            pass

    original_get = peer.get_thread

    async def read(thread):
        return replace(peer.view, thread='999') if thread == '999' else await original_get(thread)

    peer.get_thread = read
    cfg = parse({'auto_title': True, 'triggers': {'assistant_message': True}})
    e = Consumer(cfg, peer, Judge(), store, {'123': scope, '999': replace(scope, thread='999')},
                 titles=titles, coalesce=0)
    await e.start()
    try:
        with bound(live) as context:
            gen = e.new_work('123')
            e.submit(Event('123', 'assistant_message', 'old', gen, 'old title evidence',
                           session_id='sid', turn_id='turn', context=context))
            await until(entered.is_set)
            run = titles.forks.runs['sid']
            e.submit(Event('999', 'assistant_message', 'other', e.new_work('999'), 'other target', session_id='sid'))
            await asyncio.wait_for(other_done.wait(), .3)
            assert not release.is_set()  # progressed while the first fork was blocked
            if reason == 'new_revision':
                e.submit(Event('123', 'assistant_message', 'new', gen, 'new evidence without native authority'))
            elif reason == 'stop':
                e.stop('123')
            elif reason == 'unload':
                await asyncio.wait_for(e.aclose(), 1)
            await until(lambda: bool(interrupted))
            await until(run.done.is_set)
            await e.drain()
        assert len(requests) == 1 and len(interrupted) == 1
        assert run.cancelled.is_set() and not run.thread.is_alive()
        assert fork_threads == [run.thread]
        assert not peer.patches
        assert titles.db.get_session_title('sid') == 'Business [42]'
        assert parent._session_messages[-1]['content'] == 'SYNTHETIC complete stage'
    finally:
        release.set()
        await e.aclose()


@pytest.mark.asyncio
async def test_noncooperative_deadline_keeps_session_slot_until_real_exit(live, monkeypatch):
    _, titles, requests, response, *_ = live
    import thread_status.cache_fork as module
    monkeypatch.setattr(module, 'FORK_TIMEOUT', .5)
    monkeypatch.setattr(module, 'JOIN_TIMEOUT', .02)
    entered, release = threading.Event(), threading.Event()
    response['on_request'] = lambda: (entered.set(), release.wait(5))
    with bound(live) as context:
        task = asyncio.create_task(titles.generate('sid', None, state(), context))
        await until(entered.is_set)
        run = titles.forks.runs['sid']
        try:
            with pytest.raises(TimeoutError):
                await task
            assert run.thread.is_alive() and run.cancelled.is_set()
            with pytest.raises(NativeRouteUnavailable, match='native_fork_inflight'):
                await titles.generate('sid', None, state(), context)
            assert len(requests) == 1
        finally:
            release.set()
            await until(run.done.is_set)
            run.thread.join(timeout=.1)
    assert not run.thread.is_alive()


@pytest.mark.asyncio
async def test_deadline_during_builder_fences_request_and_cleans_late_fork(live, monkeypatch):
    _, titles, requests, *_ = live
    from agent.background_review import build_cache_parity_fork
    import thread_status.cache_fork as module
    entered, release = threading.Event(), threading.Event()
    forks = []

    def build(agent, task_cfg=None, *, max_iterations, write_origin='background_review'):
        fork, rt, routed = build_cache_parity_fork(agent, task_cfg, max_iterations=max_iterations,
                                                 write_origin=write_origin)
        forks.append(fork)
        entered.set()
        assert release.wait(5)
        return fork, rt, routed

    monkeypatch.setattr('agent.background_review.build_cache_parity_fork', build)
    monkeypatch.setattr(module, 'FORK_TIMEOUT', .5)
    monkeypatch.setattr(module, 'JOIN_TIMEOUT', .02)
    titles = NativeTitles(titles.db, None, titles.home)
    with bound(live) as context:
        task = asyncio.create_task(titles.generate('sid', None, state(), context))
        await until(entered.is_set)
        run = titles.forks.runs['sid']
        try:
            with pytest.raises(TimeoutError):
                await task
        finally:
            release.set()
            await until(run.done.is_set)
            run.thread.join(timeout=.1)
    assert not requests and not run.thread.is_alive()
    assert len(forks) == 1 and forks[0].client is None


@pytest.mark.asyncio
@pytest.mark.parametrize('ambiguous,rename', [(False, True), (True, True), (False, False), (True, False)])
async def test_one_coalesced_batch_one_jev_one_fork_one_write(live, setup, ambiguous, rename):
    _, titles, requests, response, *_ = live
    store, peer, scope = setup
    if ambiguous:
        response['text'] = '{"status":"s0","title":"Business [42] new topic"}' if rename else '{"status":"s0","title":null}'
    calls = []

    class Judge:
        async def decide(self, config, candidates, evidence):
            calls.append(evidence)
            return Decision('NO_CHANGE' if ambiguous else 's0', False, False, rename, ambiguous)

        async def aclose(self):
            pass

    e = Consumer(vocabulary(), peer, Judge(), store, {'123': scope}, titles=titles, coalesce=.01)
    await e.start()
    try:
        with bound(live) as context:
            gen = e.new_work('123')
            for n in range(10):
                e.submit(Event('123', 'tool_message', str(n), gen, 'tool evidence', session_id='sid', context=context))
            e.submit(Event('123', 'assistant_message', 'final', gen, 'final evidence', phase='final',
                           session_id='sid', turn_id='turn', context=context))
            await e.drain()
        assert len(calls) == 1
        assert len(requests) == int(rename or ambiguous)
        assert len(peer.patches) == 1
        assert peer.view.name == '[done] Business [42]' + (' new topic' if rename else '')
        assert e.diagnostics['native_title_verified'] == int(rename)
    finally:
        await e.aclose()
