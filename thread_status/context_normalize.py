"""Cache-only status-prefix normalization before the gateway pins context bytes."""
from dataclasses import replace

from .discord_peer import metadata_path
from .titles import strip_prefixes
from .prefix_policy import removal_recognition

_DIAGNOSTIC_LIMIT = 2**31 - 1


def _count(runtime, code):
    # Fixed keys, saturating values; never log names, message text or exception strings.
    runtime.diagnostics[code] = min(runtime.diagnostics[code] + 1, _DIAGNOSTIC_LIMIT)


def _chat_name(runtime, source):
    import discord

    thread_id = source.thread_id
    if (not thread_id or source.chat_id != thread_id
            or thread_id in runtime.operations.exclude_threads):
        return None
    scope = runtime.scopes.get(thread_id)  # In-memory static/dynamic snapshot, never SQLite.
    parent_id = source.parent_chat_id
    if scope is None and parent_id not in runtime.operations.enroll_parents:
        return None
    if scope is not None and (source.guild_id != scope.guild or parent_id != scope.parent):
        return None

    channel = runtime.native.get_channel(int(thread_id)) if runtime.native else None
    if not isinstance(channel, discord.Thread) or not isinstance(channel.parent, (discord.TextChannel, discord.ForumChannel)):
        _count(runtime, 'context_suffix_unknown')
        return None
    if (str(channel.id) != thread_id or str(channel.guild.id) != source.guild_id
            or str(channel.parent_id) != parent_id):
        return None
    # Parent opt-in anticipates enrollment, but does not confer admission/rename authority.
    # Its shape policy matches dynamic enrollment (known text/news, public/private thread).
    if scope is None and (channel.type.value not in (11, 12) or channel.parent.type.value not in (0, 5)):
        return None

    name = channel.name
    path = metadata_path(channel)
    # Exact SDK suffix + exact adapter path: do not split on '/', which may be business text.
    # A stale SDK cache or Hermes SemanticThreadRenames display alias deliberately fails open.
    if not name or source.chat_name != path + name:
        _count(runtime, 'context_suffix_unknown')
        return None
    prefixes = runtime.removal_prefixes(thread_id, parent_id)
    recognized = removal_recognition(runtime.vocabulary, runtime.owned_prefixes,
                                     runtime.thread_owned_prefixes, runtime.legacy_owned_prefixes)
    base = strip_prefixes(name, tuple(p for p in prefixes if type(p) is str and p), recognized=recognized)
    if base == name:
        return None
    if not base.strip():
        _count(runtime, 'context_empty_name')
        return None
    return path + base


class ContextNormalization:
    async def pre_gateway_dispatch(self, *, event=None, **kwargs):
        """Always return None: never consume input, rewrite text, authorize or schedule work.

        ainvoke_hook awaits this on the caller's gateway loop. No awaits, I/O, SDK fetches,
        database access or background tasks; commit the replacement only after all checks.
        """
        try:
            if self.closed or not self.operations.enabled or not self.operations.normalize_context:
                return None
            source = event.source
            if (getattr(source.platform, 'value', source.platform) != 'discord'
                    or source.chat_type != 'thread'):
                return None
            name = _chat_name(self, source)
            if name is not None and name != source.chat_name:
                copied = replace(source, chat_name=name)
                # replace() omits non-fields: retain transport/identity/auth provenance and
                # other plugins' trusted-sender annotations, without changing dataclass fields.
                copied.__dict__.update((k, v) for k, v in vars(source).items() if k not in vars(copied))
                _count(self, 'context_normalized')
                event.source = copied
        except Exception:
            _count(self, 'context_normalize_error')
        return None
