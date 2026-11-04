"""Conservative dispatch debits survive lost responses and cancellation."""
import asyncio

import pytest

from thread_status.engine import Event
from test_rename_budget import rig as rig, user, final


@pytest.mark.asyncio
@pytest.mark.parametrize('applied', [False, True])
async def test_cancelled_dispatch_keeps_slot_until_window_reopens(rig, applied):
    engine, peer, clock = rig
    original = peer.rename
    entered = asyncio.Event()

    async def ambiguous(thread, name):
        if applied:
            await original(thread, name)
        entered.set()
        await asyncio.Event().wait()

    peer.rename = ambiguous
    event = Event('123', 'user_message', 'cancel', engine.new_work('123'), 'request')
    prefix = engine.config.prefixes[1]
    engine._set_status(event, prefix)
    task = asyncio.create_task(engine._rename(event, engine.config, prefix))
    await asyncio.wait_for(entered.wait(), .5)
    assert list(engine.rename_history['123']) == [1000]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(engine.rename_history['123']) == [1000]
    peer.rename = original
    if applied:
        # An equality read observes our cancelled-but-applied PATCH: no refund.
        await engine._flush_rename('123')
        assert list(engine.rename_history['123']) == [1000]
    await final(engine)
    assert len(engine.rename_history['123']) == 2
    engine.stop('123', '/stop')
    await engine.drain()
    assert not peer.view.name.startswith('[已暂停]')
    assert engine.rename_report()['threads']['123']['due'] == 1600
    await clock.advance(599)
    assert not peer.view.name.startswith('[已暂停]')
    await clock.advance(1)
    assert peer.view.name == '[已暂停] Business [42]'


@pytest.mark.asyncio
async def test_pre_dispatch_get_failure_does_not_spend_name_budget(rig):
    engine, peer, clock = rig
    original = peer.get_thread

    async def fail(thread):
        raise OSError('GET failed before PATCH')

    peer.get_thread = fail
    await user(engine)
    assert not engine.rename_history['123'] and not peer.patches
    peer.get_thread = original
    await clock.advance(120)
    assert list(engine.rename_history['123']) == [1120]
    assert len(peer.patches) == 1
