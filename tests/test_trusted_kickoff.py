"""Trusted kickoff admission does not borrow a Discord message ID or human GET."""
import asyncio
from types import SimpleNamespace

import pytest

from test_dynamic_enrollment import runtime_at, settle, KEY
from thread_status.context_hooks import KICKOFF, issue_kickoff


def source(**changes):
    fields = dict(platform=SimpleNamespace(value='discord'), chat_type='thread',
                  chat_id='123', thread_id='123', scope_id='456',
                  parent_chat_id='789', user_id='42')
    fields.update(changes)
    return SimpleNamespace(**fields)


@pytest.mark.asyncio
async def test_kickoff_commits_only_after_dispatch_and_never_gets_message(tmp_path, monkeypatch):
    async with runtime_at(tmp_path, enabled=True, kickoff_trusted_user_id='42', kickoff_plugin_id='fake-kickoff') as (rt, peer, _):
        ticket = issue_kickoff(rt, source(), KEY, 'Synthetic kickoff task')
        assert ticket and ticket.claim.startswith('kickoff:')
        assert ticket.claim != '' and not ticket.claim.isdecimal()
        monkeypatch.setattr(peer, 'get_message', lambda *_: pytest.fail('synthetic kickoff must not GET a human message'))
        class Agent:
            pass
        from contextvars import copy_context
        from weakref import ref
        agent = Agent()
        agent.session_id = 'session'
        agent._current_turn_id = 'turn'
        agent._gateway_session_key = KEY
        data = {'KICKOFF': ticket, 'CLAIM': ticket.claim, 'THREAD_ID': '123',
                'SCOPE_ID': '456', 'PARENT_CHAT_ID': '789', 'SESSION_KEY': KEY,
                'MESSAGE_ID': '', 'ID': 'session', 'AGENT_REF': ref(agent)}
        route = (data, copy_context())
        submitted = []
        submit = rt.consumer.submit
        def record(event):
            submitted.append(event)
            return submit(event)
        monkeypatch.setattr(rt.consumer, 'submit', record)
        job = asyncio.create_task(rt._admit_kickoff(route, 'session', 'turn'))
        await asyncio.sleep(0)
        assert not rt.admissions and not rt.consumer.scopes
        ticket.dispatched = True
        ticket.done.set()
        await job
        assert rt.admissions[('123', ticket.claim)] == rt.consumer.generations['123']
        assert rt.sessions[KEY] == '123' and ticket.admitted
        assert rt.turns[('session', 'turn')][0] == '123'
        assert [(e.id, e.defer_semantic, e.session_id, e.turn_id) for e in submitted[:2]] == [
            (ticket.claim, True, '', ''), (ticket.claim, False, 'session', 'turn')]
        assert rt.consumer.diagnostics['duplicate'] == 0
        assert rt.diagnostics['native_turn_bound'] >= 1
        ticket.bound_turn = ('session', 'turn')
        rt._context_output(route, 'session', 'turn', 'assistant_message', 'stage:0',
                           'Synthetic progress', 'stage', False)
        assert rt.diagnostics['native_assistant_message'] == 1
        await settle(rt)
        assert peer.view.name == '[执行中] Synthetic Business'


@pytest.mark.asyncio
async def test_failed_dispatch_and_real_human_supersession_fail_closed(tmp_path):
    async with runtime_at(tmp_path, enabled=True, kickoff_trusted_user_id='42', kickoff_plugin_id='fake-kickoff') as (rt, peer, _):
        ticket = issue_kickoff(rt, source(), KEY, 'Synthetic kickoff task')
        ticket.failed = True
        ticket.done.set()
        await rt._admit_kickoff(({'KICKOFF': ticket}, None), 'session', 'turn')
        assert not rt.admissions and not rt.consumer.scopes
        assert issue_kickoff(rt, source(user_id='13'), KEY, 'task') is None
        await rt._ensure_enrolled({'thread_id': '123', 'chat_type': 'thread', 'scope_id': '456'})
        ticket = issue_kickoff(rt, source(), KEY, 'Synthetic kickoff task')
        rt.consumer.human_activity('123')
        ticket.dispatched = True
        ticket.done.set()
        agent = SimpleNamespace(session_id='session', _current_turn_id='turn',
                                _gateway_session_key=KEY)
        await rt._admit_kickoff(({'KICKOFF': ticket, 'AGENT_REF': lambda: agent}, None),
                                'session', 'turn')
        assert ('123', ticket.claim) not in rt.admissions


@pytest.mark.asyncio
async def test_ticket_is_task_local_and_one_turn(tmp_path):
    async with runtime_at(tmp_path, enabled=True, kickoff_trusted_user_id='42', kickoff_plugin_id='fake-kickoff') as (rt, _, _):
        ticket = issue_kickoff(rt, source(), KEY, 'task')
        assert KICKOFF.get() is None
        token = KICKOFF.set(ticket)
        try:
            assert KICKOFF.get() is ticket
            ticket.bound_turn = ('session', 'turn')
            assert ticket.bound_turn != ('session', 'unrelated')
        finally:
            KICKOFF.reset(token)
        assert KICKOFF.get() is None

@pytest.mark.asyncio
async def test_task_route_accepts_only_matching_live_ticket(tmp_path, monkeypatch):
    from gateway.run import GatewayRunner
    from gateway.session import SessionContext, SessionSource
    from gateway.config import Platform
    from gateway.session_context import clear_session_vars, set_current_session_id
    from agent.subagent_lifecycle import bind_subagent_parent
    from thread_status.context_hooks import task_route
    class Agent(SimpleNamespace):
        pass
    async with runtime_at(tmp_path, enabled=True, kickoff_trusted_user_id='42', kickoff_plugin_id='fake-kickoff') as (rt, _, _):
        monkeypatch.setenv('HERMES_HOME', str(rt.home))
        agent = Agent(session_id='sid', _current_turn_id='turn', _current_task_id='task',
                      _gateway_session_key=KEY, _session_messages=[])
        src = SessionSource(platform=Platform.DISCORD, chat_id='123', thread_id='123',
                            chat_type='thread', guild_id='456', parent_chat_id='789',
                            user_id='42', message_id='')
        context = SessionContext(src, [Platform.DISCORD], {}, session_key=KEY)
        tokens = GatewayRunner._set_session_env(SimpleNamespace(adapters={}), context)
        set_current_session_id('sid')
        ticket = issue_kickoff(rt, source(), KEY, 'Synthetic kickoff task')
        try:
            with bind_subagent_parent(agent):
                assert task_route(rt.home, 'sid', 'turn', 'task') is not None
                token = KICKOFF.set(ticket)
                try:
                    route = task_route(rt.home, 'sid', 'turn', 'task')
                    assert route and route[0]['KICKOFF'] is ticket
                    assert route[0]['CLAIM'] == ticket.claim
                    assert route[0]['MESSAGE_ID'] == ''
                    assert task_route(rt.home, 'sid', 'wrong', 'task') is None
                    ticket.bound_turn = ('sid', 'turn')
                    agent._current_turn_id = 'other'
                    assert task_route(rt.home, 'sid', 'other', 'task') is None
                finally:
                    KICKOFF.reset(token)
        finally:
            clear_session_vars(tokens)
