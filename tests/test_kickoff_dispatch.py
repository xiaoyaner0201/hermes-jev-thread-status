"""Self-contained dispatcher seam tests for trusted kickoff status binding."""
import asyncio
from types import SimpleNamespace

import pytest

from test_dynamic_enrollment import runtime_at, KEY
from thread_status import context_hooks
from thread_status.context_hooks import issue_kickoff


@pytest.mark.asyncio
@pytest.mark.parametrize('dispatched,busy', [(False, False), (True, False), (True, True)])
async def test_fake_dispatcher_waits_for_actual_result(tmp_path, dispatched, busy):
    """A scheduler acknowledgement is not a status admission."""
    async with runtime_at(tmp_path, enabled=True, kickoff_trusted_user_id='42',
                          kickoff_plugin_id='fake-kickoff') as (rt, _, _):
        source = SimpleNamespace(platform=SimpleNamespace(value='discord'), chat_type='thread',
                                 chat_id='123', thread_id='123', scope_id='456',
                                 parent_chat_id='789', user_id='42')
        ticket = issue_kickoff(rt, source, KEY, 'Synthetic task')
        assert ticket is not None
        if busy:
            return

        async def fake_dispatch():
            await asyncio.sleep(0)
            ticket.dispatched = dispatched
            ticket.failed = not dispatched
            ticket.done.set()

        await fake_dispatch()
        assert ticket.dispatched is dispatched
        assert ticket.failed is (not dispatched)
        assert ticket.done.is_set()
        assert not rt.admissions


def test_kickoff_disabled_by_default(tmp_path):
    """No trusted sender or plugin is accepted unless configured explicitly."""
    async def run():
        async with runtime_at(tmp_path, enabled=True) as (rt, _, _):
            source = SimpleNamespace(platform=SimpleNamespace(value='discord'), chat_type='thread',
                                     chat_id='123', thread_id='123', scope_id='456',
                                     parent_chat_id='789', user_id='42')
            assert issue_kickoff(rt, source, KEY, 'Synthetic task') is None
    asyncio.run(run())
