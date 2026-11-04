"""Pure removal policy, shared by writers and cache-only normalization hooks."""


def removal_recognition(config, owned=(), thread_owned=None, legacy_owned=()):
    """None selects the unchanged legacy strip; channels needs global tokens."""
    if config.channels_present or config.channels:
        return tuple(dict.fromkeys((*config.displays, *owned, *legacy_owned,
                                    *(p for values in (thread_owned or {}).values() for p in values))))
    return None


def removal_prefixes(config, thread, parent, owned=(), thread_owned=None, legacy_owned=()):
    """Recognition is global; removal needs effective-set or same-thread evidence.

    Legacy rows are snapshotted once at schema migration, never inferred from
    today's global recognition history. Only the fallback default set gets that
    compatibility concession. No channels preserves the literal v0.2.1 sequence.
    All arguments are memory snapshots: this helper must never perform I/O.
    """
    if not config.channels_present and not config.channels:
        return (*config.displays, *owned)
    effective = config.for_parent(parent)
    return tuple(dict.fromkeys((*(p.display for p in effective.prefixes),
                                *(thread_owned or {}).get(thread, ()),
                                *(legacy_owned if effective is config else ()))))
