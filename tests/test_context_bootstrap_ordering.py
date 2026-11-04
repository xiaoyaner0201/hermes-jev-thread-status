"""Context-only discovery never gains authority over a newer human/control token."""
import asyncio

import pytest

from test_dynamic_enrollment import SOURCE, KEY, admit, settle
from test_dynamic_native import boot_dynamic
import test_host_native
from test_native_context_titles import host_context, tool

native = test_host_native.native


@pytest.mark.asyncio
async def test_cold_context_hooks_join_same_bootstrap_without_losing_output(native, monkeypatch):
    from test_native_context_titles import pre
    _, rt, _ = native
    bot, peer = await boot_dynamic(rt)
    entered, release = asyncio.Event(), asyncio.Event()
    original = peer.get_message

    async def gated(*args):
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(peer, 'get_message', gated)
    try:
        with host_context():
            pre()
            await asyncio.wait_for(entered.wait(), 2)
            tool(identity='joined-output')
            await asyncio.sleep(0)
            release.set()
            await settle(rt)
        assert rt.diagnostics['cold_human_admission'] == 1
        assert rt.diagnostics['native_tool_message'] == 1
        assert rt.diagnostics['context_bootstrap_superseded'] == 0
        assert not rt.consumer.request  # A bootstrap never fabricates a user body.
        assert not rt.admitting and not rt.admission_tokens
    finally:
        release.set()
        await rt.aclose()
        await bot.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['identity', 'eligibility'])
@pytest.mark.parametrize('newer', ['human', 'stop'])
async def test_bootstrap_fenced_across_every_peer_await(native, monkeypatch, stage, newer):
    _, rt, _ = native
    bot, peer = await boot_dynamic(rt)
    entered, release = asyncio.Event(), asyncio.Event()
    method = 'get_message' if stage == 'identity' else 'get_thread'
    original = getattr(peer, method)
    first = True

    async def gated(*args):
        nonlocal first
        if first:
            first = False
            entered.set()
            await release.wait()
        return await original(*args)

    monkeypatch.setattr(peer, method, gated)
    try:
        with host_context(key=KEY, message='10'):
            tool(identity='old-output')
            await asyncio.wait_for(entered.wait(), 2)
            if newer == 'human':
                admit(rt, message='11', text='New authoritative request')
            else:
                monkeypatch.setattr(rt, '_command_source', lambda key: {
                    **SOURCE, 'message_id': '11', 'command': '/stop'})
                rt.stopped(platform='discord', session_key=KEY, invalidation_reason='stop_command')
            for _ in range(30):
                await asyncio.sleep(0)
            release.set()
            await settle(rt)
        assert ('123', '10') not in rt.admissions
        assert ('sid', 'turn') not in rt.turns
        assert rt.diagnostics['native_tool_message'] == 0
        assert rt.diagnostics['context_bootstrap_superseded'] == 1
        assert rt.consumer.current_status['123'] == ('[执行中]' if newer == 'human' else '[已暂停]')
        if newer == 'human':
            assert rt.consumer.request['123']['text'] == 'New authoritative request'
        assert not rt.admission_tokens and not rt.admitting
    finally:
        release.set()
        await rt.aclose()
        await bot.close()
