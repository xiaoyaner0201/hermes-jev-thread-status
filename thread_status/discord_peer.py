"""discord.py public SDK facade; adapter is never mutated."""
from .closure import ThreadView


def metadata_path(channel):
    import discord
    parent, guild = channel.parent, channel.guild
    if parent and guild and isinstance(parent, discord.ForumChannel):
        return f'{guild.name} / {parent.name} / '
    if parent and guild:
        return f'{guild.name} / #{parent.name} / '
    if parent:
        return f'{parent.name} / '
    return ''


class DiscordPeer:
    def __init__(self, native):
        self.native = native

    def business_projection_token(self, thread):
        return None

    def business_projection_valid(self, thread, token):
        return True  # Discord keeps its existing GET/native-snapshot fences only.

    async def _thread(self, thread):
        import discord
        channel = await self.native.fetch_channel(int(thread))
        if not isinstance(channel, discord.Thread):
            raise ValueError('not_a_thread')
        return channel

    async def get_thread(self, thread):
        channel = await self._thread(thread)
        member = channel.guild.me
        permission = channel.permissions_for(member).manage_threads if member is not None else False
        return ThreadView(str(channel.id), str(channel.guild.id), str(channel.parent_id), channel.name,
                          channel.type.value, channel.locked, channel.archived, permission is True,
                          getattr(getattr(channel.parent, 'type', None), 'value', None))

    async def rename(self, thread, name):
        await (await self._thread(thread)).edit(name=name)

    async def archive(self, thread, archived):
        await (await self._thread(thread)).edit(archived=archived)

    async def page(self, thread, after):
        import discord
        channel = await self._thread(thread)
        return [{'id': str(m.id), 'bot': m.author.bot is True} async for m in
                channel.history(limit=100, after=discord.Object(id=int(after)), oldest_first=True)]

    async def get_message(self, thread, message):
        value = await (await self._thread(thread)).fetch_message(int(message))
        return {'id': str(value.id), 'author_id': str(value.author.id), 'bot': value.author.bot is True,
                'content': value.content, 'delivered_at': (value.edited_at or value.created_at).timestamp()}
