"""Pinned host producers and SDK gateway-cache facts, without external sockets."""
from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

import test_host_native
from test_dynamic_enrollment import Peer, settle
from test_native_context_titles import host_context, tool, final
from thread_status.operations import parse_operations

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='frozen host required')
native = test_host_native.native


async def boot_dynamic(runtime):
    import discord
    from discord.ext import commands
    runtime.operations = parse_operations({'enabled': True, 'title_updates': True, 'enroll_parents': ['789']})
    bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
    runtime.factory(bot, SimpleNamespace())
    await runtime.boot_task
    peer = Peer()
    runtime.consumer.peer = runtime.consumer.closure.peer = peer
    return bot, peer


@pytest.mark.asyncio
@pytest.mark.parametrize('first', ['tool', 'assistant', 'beginning'])
async def test_gateway_context_hook_first_enrolls_and_runs_normal_path(native, first):
    _, rt, _ = native
    bot, peer = await boot_dynamic(rt)
    try:
        with host_context():
            if first == 'tool':
                tool()
            elif first == 'assistant':
                final()
            else:
                from test_native_context_titles import pre
                pre()
        await settle(rt)
        assert rt.report()['dynamic_threads'] == 1
        assert rt.diagnostics['enroll_dynamic'] == 1
        assert rt.turns[('sid', 'turn')][0] == '123'
        if first != 'beginning':
            assert rt.diagnostics['native_' + ('tool_message' if first == 'tool' else 'assistant_message')] == 1
            assert rt.consumer.diagnostics['jev_unavailable'] == 1
        assert not peer.patches and not rt.store.candidates()
    finally:
        await rt.aclose()
        await bot.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', [11, 12])
async def test_real_sdk_cached_source_and_host_command_first(native, kind):
    import discord
    from tests.fakes.platforms.discord_standin import DiscordStandin, GUILD_ID
    from gateway.session import SessionSource, build_session_key
    from gateway.config import Platform
    from hermes_cli.plugins import fire_pre_command_hook
    _, rt, _ = native
    bot, peer = await boot_dynamic(rt)
    # Construct actual SDK objects from a labelled synthetic GUILD_CREATE payload.
    # No login, no network, no arbitrary namespace masquerading as discord.Thread.
    standin = DiscordStandin()
    parent, thread = '789', '123'
    standin.add_text_channel(parent, 'synthetic-parent')
    standin._make_thread(parent, thread, {'name': 'Synthetic Business'})
    data = standin._guild_payload()
    payload = {**standin.channels[thread], 'type': kind}
    data['channels'], data['threads'] = [standin.channels[parent]], [payload]
    guild = discord.Guild(data=data, state=bot._connection)
    bot._connection._guilds[int(GUILD_ID)] = guild
    peer.view = replace(peer.view, guild=GUILD_ID, kind=kind)
    source = SessionSource(platform=Platform.DISCORD, chat_id=thread, thread_id=thread,
                           chat_type='thread', scope_id=GUILD_ID, user_id='42')
    key = build_session_key(source)
    message = discord.Message(state=bot._connection, channel=guild.get_thread(int(thread)),
                              data=standin.inbound_message(thread, '42', '/stop', dispatch=False))
    bot_payload = standin.inbound_message(thread, '43', '/stop', dispatch=False)
    bot_payload['author'] = {**bot_payload['author'], 'bot': True}
    bot_message = discord.Message(state=bot._connection, channel=guild.get_thread(int(thread)), data=bot_payload)
    bot._connection._messages.append(bot_message)
    try:
        fire_pre_command_hook(surface='gateway', command='stop', alias_used='stop', args_raw='',
                              session_key=key, platform='discord')
        await settle(rt)
        assert not rt.consumer.scopes and not peer.patches
        bot._connection._messages.append(message)
        attested = rt._command_source(key)
        assert attested == {'thread_id': thread, 'chat_type': 'thread', 'scope_id': GUILD_ID,
                            'user_id': '42', 'message_id': str(message.id), 'command': '/stop'}
        for bad in ('agent:main:discord:group:123:123', 'agent:main:discord:thread:789:123',
                    'agent:main:discord:thread:123:0123', 'agent:main:telegram:thread:123:123'):
            assert rt._command_source(bad) is None
        fire_pre_command_hook(surface='gateway', command='stop', alias_used='stop', args_raw='',
                              session_key=key, platform='discord')
        await settle(rt)
        assert rt.diagnostics['enroll_dynamic'] == 1
        assert peer.view.name == 'Synthetic Business' and not peer.patches
        assert thread not in rt.consumer.current_status
        assert rt.consumer.scopes[thread].guild == GUILD_ID
    finally:
        await rt.aclose()
        await bot.close()


@pytest.mark.asyncio
async def test_dynamic_peer_parent_type_is_from_actual_sdk(native):
    import discord
    from tests.fakes.platforms.discord_standin import DiscordStandin, GUILD_ID
    from thread_status.discord_peer import DiscordPeer
    _, rt, _ = native
    bot, _ = await boot_dynamic(rt)
    standin = DiscordStandin()
    standin.add_text_channel('789', 'synthetic-parent')
    standin._make_thread('789', '123', {'name': 'Synthetic Business'})
    bot._connection.user = discord.ClientUser(state=bot._connection, data=standin._bot_user())
    try:
        for parent_kind in (0, 15):
            data = standin._guild_payload()
            data['channels'] = [{**standin.channels['789'], 'type': parent_kind}]
            data['threads'] = [standin.channels['123']]
            guild = discord.Guild(data=data, state=bot._connection)
            bot._connection._guilds[int(GUILD_ID)] = guild
            async def fetch(channel):
                return guild.get_thread(channel)
            sdk = DiscordPeer(SimpleNamespace(fetch_channel=fetch))
            view = await sdk.get_thread('123')
            assert view.kind == 11 and view.parent_kind == parent_kind
    finally:
        await rt.aclose()
        await bot.close()
