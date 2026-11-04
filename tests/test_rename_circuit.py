"""Circuit probes retain the normal projection authority and finite cooldown."""
from dataclasses import replace

import pytest

from test_rename_budget import rig as rig, user


@pytest.mark.asyncio
async def test_failed_probes_grow_to_finite_cap(rig):
    engine, peer, clock = rig
    calls = []

    async def fail(thread):
        calls.append(clock())
        raise OSError('outage')

    peer.get_thread = fail
    await user(engine)
    await clock.advance(120)
    await clock.advance(240)
    for cooldown in (600, 1200, 2400, 4800, 4800):
        report = engine.rename_report()['threads']['123']
        assert report['blocked'] and report['due'] == clock() + cooldown
        count = len(calls)
        await user(engine, str(clock()))
        await clock.advance(cooldown - 1)
        assert len(calls) == count
        await clock.advance(1)
        assert len(calls) == count + 1
    assert engine.diagnostics['rename_attempts_exhausted'] == 1
    assert engine.diagnostics['rename_probe'] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize('blocker', ['permission', 'scope', 'archived', 'generation', 'manual'])
async def test_circuit_probe_uses_normal_guards(rig, blocker):
    engine, peer, clock = rig
    original = peer.get_thread

    async def fail(thread):
        raise OSError('outage')

    peer.get_thread = fail
    await user(engine)
    event = engine.rename_pending['123'].event
    await engine._rename(event, engine.config, engine.config.prefixes[1],
                         'Approved [42]', peer.view.name)
    await clock.advance(120)
    await clock.advance(240)
    peer.get_thread = original
    if blocker == 'permission':
        peer.view = replace(peer.view, manage_threads=False)
    elif blocker == 'scope':
        peer.view = replace(peer.view, parent='outside')
    elif blocker == 'archived':
        peer.view = replace(peer.view, archived=True)
    elif blocker == 'generation':
        engine.invalidate('123', 'reset')
    else:
        peer.view = replace(peer.view, name='Human [42]')
    await clock.advance(600)
    assert not peer.patches
    assert engine.rename_report()['pending_count'] == 0
