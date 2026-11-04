"""F4: activity admission is broader than the allowed semantic envelope."""
from contextvars import ContextVar, copy_context
from dataclasses import replace

import pytest

from thread_status.closure import Closure, Receipt
from thread_status.config import parse
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision
from test_consumer_closure import facts
from test_tail_titles import Titles

OWNER = ContextVar('synthetic_allowed_owner', default='missing')


class Judge:
    def __init__(self):
        self.calls = []

    async def decide(self, config, candidates, state):
        self.calls.append((candidates, state))
        return Decision('s0', True, True, True)

    async def aclose(self):
        pass


class ContextTitles(Titles):
    async def generate(self, session, expected, state, context):
        assert session == 'sid'
        assert context.get(OWNER) == 'allowed'
        return await super().generate(session, expected, state, context)


def vocabulary(auto):
    return parse({'auto_title': auto, 'triggers': {'assistant_message': True}, 'prefixes': [
        {'display': '[done]', 'description': 'done', 'triggers': {'assistant_message': 'jev'},
         'auto_close': True, 'auto_close_delay_seconds': 1000}]})


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['allowed_first', 'disabled_first'])
@pytest.mark.parametrize('phase', ['stage', 'final'])
@pytest.mark.parametrize('auto', [False, True])
async def test_latest_allowed_envelope_payload_title_and_receipt(setup, order, phase, auto):
    store, peer, scope = setup
    cfg, judge, titles = vocabulary(auto), Judge(), ContextTitles()
    closure = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                      enabled=True, exclusive_writer=True, clock=lambda: 101.)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, titles=titles, closure=closure, coalesce=.01)
    await e.start()
    try:
        gen = e.new_work('123')
        context = copy_context()
        context.run(OWNER.set, 'allowed')
        receipt = Receipt('123', 'task-1', 'approved', '10', 100., gen, 'final')
        allowed = Event('123', 'assistant_message', 'allowed', gen, 'allowed evidence', phase=phase,
                        session_id='sid', turn_id='turn', context=context,
                        receipt=receipt if phase == 'final' else None)
        bad_context = copy_context()
        bad_context.run(OWNER.set, 'DISABLED')
        disabled = Event('123', 'tool_message', 'disabled', gen, 'DISABLED CONTENT', phase='final',
                         session_id='disabled', turn_id='disabled', context=bad_context,
                         receipt=replace(receipt, message='99'))
        for event in ((allowed, disabled) if order == 'allowed_first' else (disabled, allowed)):
            assert e.submit(event)
        await e.drain()
        assert len(judge.calls) == 1
        evidence = {'text': 'allowed evidence', 'redacted': False, 'truncated': False, 'coalesced': False,
                    'redaction_policy': 'best-effort bearer/key-value/email; NOT a secret detector; opt-in minimal text only'}
        expected = {
            'event': 'assistant_message', 'phase': phase, 'scope': 'task', 'task_scope': 'task-1',
            'request': {'missing': True}, 'visible_evidence': evidence,
            'events': [{'event': 'assistant_message', 'phase': phase, 'evidence': evidence}],
            'previous_status': None, 'title_requested': auto,
            'base_title': 'Business [42]' if auto else '', 'title_projection_owned': auto,
            'trusted_work_facts': 'Scoped owned-work checks required for closure; these outputs are not send receipts.'}
        assert judge.calls == [(cfg.prefixes, expected)]
        assert len(titles.calls) == len(titles.writes) == int(auto)
        assert peer.view.name == '[done] ' + (titles.proposal if auto else 'Business [42]')
        if phase == 'final':
            assert store.candidates()['123']['message'] == '10'
            assert store.candidates()['123']['due'] == 1100.
        else:
            assert not store.candidates()
    finally:
        await e.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('archived', [False, True])
async def test_disabled_only_zero_semantic_calls_still_revokes_closure(setup, archived):
    store, peer, scope = setup
    cfg, judge, titles = vocabulary(True), Judge(), ContextTitles()
    closure = Closure(store, peer, {'123': scope}, cfg, lambda _: facts(),
                      enabled=True, exclusive_writer=True, clock=lambda: 101.)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, titles=titles, closure=closure, coalesce=0)
    gen = e.new_work('123')
    assert await closure.consider(cfg.prefixes[0], Decision('s0', True, True),
                                  Receipt('123', 'task-1', 'approved', '10', 100., gen, 'final'))
    if archived:
        closure.clock = lambda: 1101.
        await closure.tick()
        assert peer.view.archived
    assert e.submit(Event('123', 'tool_message', 'disabled', gen, 'DISABLED CONTENT',
                          session_id='disabled', turn_id='turn'))
    if archived:
        assert store.candidates()['123']['phase'] == 'recover'
    else:
        assert not store.candidates()
    await e.start()
    try:
        await e.drain()
        assert not judge.calls and not titles.calls and not titles.writes
        assert not store.candidates() and not peer.view.archived
        assert peer.patches == ([{'archived': True}, {'archived': False}] if archived else [])
    finally:
        await e.aclose()
