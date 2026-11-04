"""Actual SDK cache + PluginManager + pinned producer quick-alias correlation."""
from dataclasses import replace

import pytest

from test_dynamic_enrollment import settle
from test_dynamic_native import boot_dynamic
import test_host_native
from test_host_hook_probes import host_runner
from thread_status.config import parse

native = test_host_native.native


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['alias', 'args', 'no_slash', 'exec', 'unrelated', 'different_args',
                                 'builtin', 'detached'])
async def test_quick_alias_real_sdk_cache_requires_exact_trusted_expansion(native, case):
    import discord
    from tests.fakes.platforms.discord_standin import DiscordStandin, GUILD_ID
    from gateway.session import SessionSource, build_session_key
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent
    from hermes_cli.plugins import fire_pre_command_hook
    _, rt, _ = native
    bot, peer = await boot_dynamic(rt)
    standin = DiscordStandin()
    standin.add_text_channel('789', 'synthetic-parent')
    standin._make_thread('789', '123', {'name': 'Synthetic Business'})
    data = standin._guild_payload()
    data['channels'], data['threads'] = [standin.channels['789']], [standin.channels['123']]
    guild = discord.Guild(data=data, state=bot._connection)
    bot._connection._guilds[int(GUILD_ID)] = guild
    peer.view = replace(peer.view, guild=GUILD_ID)
    source = SessionSource(platform=Platform.DISCORD, chat_id='123', thread_id='123', chat_type='thread',
                           scope_id=GUILD_ID, user_id='42')
    key = build_session_key(source)
    cached = '/help' if case == 'builtin' else '/unrelated' if case == 'unrelated' else '/fastmodel'
    if case == 'args':
        cached += ' --provider synthetic'
    payload = standin.inbound_message('123', '42', cached, dispatch=False)
    message = discord.Message(state=bot._connection, channel=guild.get_thread(123), data=payload)
    bot._connection._messages.append(message)
    literal = '/model synthetic-model' + (' --provider synthetic' if case == 'args' else '')
    cfg = parse({'prefixes': [{'display': '[model]', 'description': 'model',
                              'triggers': {'command_list': [literal]}}]})
    rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
    runner = host_runner(key)
    target = '/model other-model' if case == 'different_args' else '/model synthetic-model'
    if case == 'no_slash':
        target = target.lstrip('/')
    runner.config = {'quick_commands': {
        'help' if case == 'builtin' else 'fastmodel': {
            'type': 'exec' if case == 'exec' else 'alias', 'target': target}}}
    accepted = case in ('alias', 'args', 'no_slash')
    try:
        if case == 'detached':
            fire_pre_command_hook(surface='gateway', command='model', alias_used='model',
                                  args_raw='synthetic-model', session_key=key, platform='discord')
        else:
            # Negatives still use a real producer, but its current event does not
            # match the cached command's trusted type=alias expansion.
            event = MessageEvent(text=cached if accepted else literal, source=source)
            await runner._hm_resolve_command(event, source, key)
        await settle(rt)
        assert bool(rt.consumer.scopes) is accepted
        assert bool(peer.patches) is accepted
        if accepted:
            assert rt.consumer.current_status['123'] == '[model]'
            assert peer.patches == [{'name': '[model] Synthetic Business'}]
        else:
            assert rt.diagnostics['enroll_rejected_unverified'] == 1
    finally:
        await rt.aclose()
        await bot.close()
