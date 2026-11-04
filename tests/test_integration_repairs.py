"""Audit-targeted counted synthetic checks; no external inference or host patches."""
from dataclasses import replace
import time

import httpx
import pytest

from thread_status.engine import Consumer, Event
from thread_status.jev import JevClient, Decision, payload, validate_result
from thread_status.publisher import Publisher
from test_consumer_closure import config, facts, SyntheticJev
from test_tail_titles import Titles, event, vocabulary
from test_jev import synthetic_result


class Auxiliary(Titles):
    def __init__(self):
        super().__init__()
        self.checks = []
        self.choice = 's0'

    async def assess(self, session, state, context, candidates, rename):
        self.checks.append((session, state, rename))
        self.entered.set()
        await self.release.wait()
        return self.choice, self.proposal if rename else None


def test_low_status_preserves_independent_questions():
    cfg = vocabulary()
    request = payload(cfg, cfg.route('assistant_message').candidates, {'title_requested': True})
    result = synthetic_result(confidence=.5)
    result['answers']['rename'] = {'type': 'noul', 'noul': .99}
    decision = validate_result(result, request, allow_ambiguous=True)
    assert decision.ambiguous and decision.choice == 'NO_CHANGE'
    assert decision.complete and decision.close and decision.rename
    result['answers']['status']['confidence'] = .99
    result['answers']['rename']['noul'] = .3
    result['answers']['complete']['noul'] = .2
    decision = validate_result(result, request, allow_ambiguous=True)
    assert decision.choice == 's0' and not decision.ambiguous
    assert not decision.rename and not decision.complete and decision.close


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected', [('clear', 0), ('ambiguous', 1), ('combined', 1),
                                         ('malformed', 0), ('timeout', 0), ('unknown', 1)])
async def test_counted_jev_first_bounded_auxiliary(setup, case, expected):
    store, peer, scope = setup
    requests = []
    async def response(request):
        requests.append(request)
        if case == 'timeout':
            raise httpx.ReadTimeout('SYNTHETIC')
        result = synthetic_result(confidence=.5 if case in ('ambiguous', 'combined', 'unknown') else .99)
        if case == 'malformed':
            result['answers']['status']['confidence'] = float('nan')
        if case == 'combined':
            result['answers']['rename'] = {'type': 'noul', 'noul': .99}
        return httpx.Response(200, json=result)
    auxiliary = Auxiliary()
    if case == 'unknown':
        auxiliary.choice = 'NO_CHANGE'
    e = Consumer(vocabulary(case == 'combined'), peer,
                 JevClient('SYNTHETIC', transport=httpx.MockTransport(response)), store,
                 {'123': scope}, titles=auxiliary, auxiliary=auxiliary, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'stage', gen, 'Business [42] topic'))
        await e.drain()
        e.submit(event('assistant_message', 'final', gen, 'Business [42] topic', phase='final'))
        await e.drain()
        assert len(requests) == 1
        assert len(auxiliary.checks) == expected
        assert not auxiliary.calls  # combined path never separately generates a title
        if case == 'combined':
            assert auxiliary.checks[0][2] is True
            assert peer.view.name == '[done] Business [42] new topic'
            assert len(auxiliary.writes) == 1
        elif case in ('ambiguous', 'clear'):
            assert peer.view.name == '[done] Business [42]'
        elif case == 'unknown':
            assert peer.view.name == 'Business [42]'
            assert e.diagnostics['status_unknown_kept'] == 1
        else:
            assert not peer.patches
            assert e.diagnostics['decision_failed'] == 1
    finally:
        await e.aclose()


@pytest.mark.asyncio
async def test_new_revision_during_ambiguity_invalidates_and_only_one_followup(setup):
    store, peer, scope = setup
    class Ambiguous(SyntheticJev):
        async def decide(self, config, candidates, state):
            self.calls.append(state)
            return Decision('NO_CHANGE', False, False, True, True)
    judge, auxiliary = Ambiguous(), Auxiliary()
    auxiliary.release.clear()
    e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=auxiliary, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'old', gen, 'old topic'))
        await auxiliary.entered.wait()
        for n in range(20):
            e.submit(event('assistant_message', str(n), gen, f'new topic {n}'))
        auxiliary.release.set()
        await e.drain()
        assert len(judge.calls) == len(auxiliary.checks) == 2
        assert len(auxiliary.writes) == len(peer.patches) == 1
        assert 'new topic 19' in str(auxiliary.checks[-1])
        assert e.diagnostics['stale_decision'] == 1
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('timing', ['after', 'inflight', 'newer', 'native', 'promoting_newer'])
async def test_publisher_duplicate_promotes_receipt_without_semantic_replay(setup, timing):
    from thread_status.closure import Closure
    store, peer, scope = setup
    cfg, judge = config(delay=120), SyntheticJev()
    closure = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                      enabled=True, exclusive_writer=True)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, closure=closure, coalesce=0)
    await e.start()
    generation = e.new_work('123')
    publisher = Publisher(e, peer, 'synthetic-approved', 'bot')
    original = peer.get_message
    async def observed(thread, message):
        return {**await original(thread, message), 'delivered_at': time.time()}
    peer.get_message = observed
    args = dict(thread='123', task='task-1', message='10', generation=generation, body='synthetic final')
    try:
        if timing == 'inflight':
            judge.release.clear()
        if timing == 'native':
            args.update(session_id='sid', turn_id='turn')
            assert e.submit(event('assistant_message', 'stage', generation, 'synthetic final'))
        else:
            assert await publisher.delivered(**args, phase='stage')
        if timing == 'inflight':
            await judge.entered.wait()
        else:
            await e.drain()
        if timing == 'newer':
            e.submit(Event('123', 'tool_message', 'later', generation, 'new work'))
            await e.drain()
        if timing == 'promoting_newer':
            original_get = peer.get_thread
            async def changed_during_gate(thread):
                peer.get_thread = original_get
                e.submit(Event('123', 'tool_message', 'later', generation, 'new work during receipt gate'))
                return await original_get(thread)
            peer.get_thread = changed_during_gate
        assert await publisher.delivered(**args, phase='final')
        judge.release.set()
        await e.drain()
        assert len(judge.calls) == (2 if timing in ('newer', 'promoting_newer') else 1)
        assert not any('archived' in patch for patch in peer.patches)
        if timing in ('newer', 'promoting_newer'):
            assert not store.candidates()
            assert e.diagnostics['receipt_semantics_stale' if timing == 'newer' else 'closure_blocked'] == 1
        else:
            candidate = store.candidates()['123']
            assert candidate['message'] == '10'
            assert e.diagnostics['closure_promoted'] == 1
            assert not await publisher.delivered(**args, phase='final')
            await e.drain()
            assert store.candidates()['123']['due'] == candidate['due']
    finally:
        await e.aclose()


def test_canonical_first_match_and_qualified_unknown():
    from thread_status.config import parse
    rows = [
        {'display': '[qualified]', 'description': 'qualified', 'triggers': {'command_list': ['/stop special']}},
        {'display': '[bare]', 'description': 'bare', 'triggers': {'command_list': ['/stop']}}]
    cfg = parse({'prefixes': rows})
    assert cfg.canonical_command('/stop') == ('', True)
    assert cfg.route('command', '/stop special').direct.display == '[qualified]'
    cfg = parse({'prefixes': list(reversed(rows))})
    command, unknown = cfg.canonical_command('/stop')
    assert not unknown and cfg.route('command', command).direct.display == '[bare]'
    assert cfg.route('assistant_message').candidates == ()


@pytest.mark.asyncio
async def test_unrelated_routes_not_frozen_on_unknown_control(setup, tmp_path):
    from thread_status.integration import Runtime
    from thread_status.operations import parse_operations
    store, peer, scope = setup
    cfg = config()
    runtime = Runtime(cfg, parse_operations({}), tmp_path / 'plugin_data' / 'status')
    e = Consumer(cfg, peer, SyntheticJev(), store, {'123': scope, '999': replace(scope, thread='999')})
    runtime.consumer = e
    runtime.sessions['known'] = '123'
    runtime.session_ids['old'] = '123'
    runtime._stopped('unknown', 'stop_command')
    runtime._command('unknown')
    runtime._reset('unknown', 'also-unknown')
    assert e.generations == {'123': 0, '999': 0}
    assert not e.stopped
    runtime._reset('old', 'new')
    assert e.generations == {'123': 1, '999': 0}
    assert e.stopped == {'123'}
    await e.aclose()


@pytest.mark.asyncio
async def test_scoped_owned_facts_need_no_universal_message_watermark(setup):
    from test_consumer_closure import closing, receipt
    store, peer, _ = setup
    closure = closing(setup, work=lambda _: replace(facts(), ledger_revision='scoped-native-snapshot', observed_through=None))
    assert await closure.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    await closure.tick()
    assert peer.view.archived
    peer.pages = [[{'id': '11', 'bot': True}]]
    await closure.tick()
    assert not peer.view.archived
    assert store.results()['123'] == 'reopened_verified'


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['{}', '{"status":"s999","title":null}',
    '{"status":"s0","title":null,"extra":true}', '{"status":"s0","title":NaN}',
    '{"status":"s0","status":"s0","title":null}', '{"status":"s0","title":"not requested"}'])
async def test_auxiliary_finite_schema_rejects_malformed(text):
    from contextvars import copy_context
    from thread_status.native_titles import NativeTitles
    class SyntheticNative(NativeTitles):
        async def _complete(self, session, messages, rename):
            return text
    target = SyntheticNative(None, None, None)
    with pytest.raises(ValueError):
        await target.assess('sid', {}, copy_context(), vocabulary().route('assistant_message').candidates, False)


@pytest.mark.asyncio
async def test_discord_repeated_retitle_uses_current_projection_when_native_protected(setup):
    from test_tail_titles import Judge
    store, peer, scope = setup
    class ProtectedNative(Titles):
        def commit(self, session, expected, title):
            return False
    titles, judge = ProtectedNative(), Judge()
    e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        generation = e.new_work('123')
        e.submit(event('assistant_message', 'one', generation, 'new topic'))
        await e.drain()
        assert peer.view.name == '[done] Business [42] new topic'
        titles.proposal = 'Business [42] another topic'
        e.submit(event('assistant_message', 'two', generation, 'another real topic'))
        await e.drain()
        assert titles.title == 'Business [42]'
        assert peer.view.name == '[done] Business [42] another topic'
        assert judge.calls[1][2]['base_title'] == 'Business [42] new topic'
        assert e.diagnostics['native_title_verified'] == 0
        assert e.diagnostics['title_projection_verified'] == 2
        assert e.diagnostics['title_projection_partial'] == 2
        assert len(titles.calls) == len(peer.patches) == 2
    finally:
        await e.aclose()
