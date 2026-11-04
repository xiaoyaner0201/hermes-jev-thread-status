"""Verified local lineage must not authorize unrelated business proposals."""
import asyncio
from dataclasses import replace

import pytest

from thread_status.engine import Event
from test_rename_budget import rig as rig
from rename_clock import settle


@pytest.mark.asyncio
@pytest.mark.parametrize('successor_kind', ['inherited', 'independent', 'same-business-independent', 'human'])
async def test_readback_lineage_is_exact_and_keeps_manual_guard(rig, successor_kind):
    engine, peer, clock = rig
    event = Event('123', 'assistant_message', 'approved', engine.new_work('123'), 'approved')
    prefix = engine.config.prefixes[-1]
    engine._set_status(event, prefix)
    baseline = peer.view.name
    original_get = peer.get_thread
    entered, release = asyncio.Event(), asyncio.Event()
    reads = 0

    async def get(thread):
        nonlocal reads
        reads += 1
        if reads == 2:
            entered.set()
            await release.wait()
        view = await original_get(thread)
        if reads == 2 and successor_kind == 'human':
            peer.view = replace(view, name='Human [42]')
        return view

    peer.get_thread = get
    first = asyncio.create_task(engine._rename(event, engine.config, prefix, 'Approved [42]', baseline))
    second = None
    try:
        await asyncio.wait_for(entered.wait(), .5)
        engine._set_status(event, engine.config.prefixes[1])
        base = ('Independent [42]' if successor_kind == 'independent' else
                'Approved [42]' if successor_kind == 'same-business-independent' else None)
        second = asyncio.create_task(engine._rename(replace(event, id='successor'), engine.config,
                                                    engine.config.prefixes[1], base, baseline if base else None))
        await settle()
        release.set()
        await asyncio.gather(first, second)
        if successor_kind == 'inherited':
            assert peer.view.name == '[执行中] Approved [42]'
            assert engine.diagnostics['rename_lineage_advanced'] == 1
            assert engine.diagnostics['projection_manual_rename'] == 0
        else:
            assert peer.view.name == ('Human [42]' if successor_kind == 'human' else '[需反馈] Approved [42]')
            assert engine.diagnostics['projection_manual_rename'] == 1
            assert len(peer.patches) == 1
    finally:
        release.set()
        await asyncio.gather(first, *([second] if second else []), return_exceptions=True)
