"""Read-only, code-identity-pinned command producer provenance; no config-file reads."""
import sys


def observed_quick_aliases(key, canonical, alias, args):
    """Snapshot only type=alias targets from the actual synchronous producer.

    pre_command carries no runner/source/config. The pinned producer is on the
    callback stack: require its exact code object and matching event fields,
    then use its own effective quick_commands accessor. Never retain a frame,
    runner, event or arbitrary config fields across the loop bridge. A detached
    hook invocation has no quick-alias authority and fails closed on rewrites.
    """
    frame = None
    try:
        from gateway.run import GatewayRunner
        frame = sys._getframe(1)
        # An absent producer code object cannot authorize any stack frame.
        producer_code = getattr(getattr(GatewayRunner, '_hm_command_hooks', None), '__code__', None)
        if producer_code is None:
            return {}
        for _ in range(32):
            if frame is None:
                break
            if frame.f_code is producer_code:
                values = frame.f_locals
                runner = values.get('self')
                event = values.get('event')
                if (not isinstance(runner, GatewayRunner) or values.get('_quick_key') != key
                        or values.get('canonical') != canonical or values.get('command') != alias
                        or event is None or event.get_command_args().strip() != args.strip()):
                    return {}
                quick = GatewayRunner._hm_quick_commands(runner)
                return {name: {'type': 'alias', 'target': row['target']}
                        for name, row in quick.items()
                        if type(name) is str and type(row) is dict and row.get('type') == 'alias'
                        and type(row.get('target')) is str}
            frame = frame.f_back
    finally:
        del frame
    return {}


def matches_cached_command(cached, expected, quick_aliases):
    """Retain verb comparison, but require exact producer expansion for rewrites."""
    try:
        if cached.split(maxsplit=1)[:1] == expected.split(maxsplit=1)[:1]:
            return True
        from gateway.platforms.event import MessageEvent
        from hermes_cli.commands import resolve_command
        from gateway.run import GatewayRunner
        event = MessageEvent(text=cached, source=None)
        command = event.get_command()
        # Same one-step expansion and built-in precedence as _hm_resolve_command.
        if not command or resolve_command(command) is not None:
            return False
        alias = quick_aliases.get(command)
        if not alias or alias.get('type') != 'alias':
            return False
        resolved = GatewayRunner._hm_expand_alias_quick_command(event, alias)
        return resolved is not None and event.text == expected
    except Exception:
        # Optional host helpers may change; never grant rewrite authority then.
        return False
