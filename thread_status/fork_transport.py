"""Narrow dispatch policy for the pinned host's detached title fork.

No credential lookup, extraction, hashing, serialization or client construction.
SDK-owned effective header maps are compared in memory and immediately discarded.
Unknown/dynamic transport authentication is not inferred from a provider label.
"""
from .cache_fork import NativeRouteUnavailable


def _same_headers(left, right, omit):
    # SDKs create fresh Omit sentinels on every property read. Compare omissions
    # as omissions; never stringify a header value (which may be a credential).
    return left.keys() == right.keys() and all(
        (isinstance(left[key], omit) and isinstance(right[key], omit))
        or left[key] == right[key] for key in left)


def _check_client(reference, client, sdk, omit):
    if (type(reference) is not sdk or type(client) is not sdk
            or getattr(reference, '_api_key_provider', None) is not None
            or getattr(client, '_api_key_provider', None) is not None
            or reference.base_url != client.base_url
            or reference.default_query != client.default_query
            or not _same_headers(reference.default_headers, client.default_headers, omit)):
        raise NativeRouteUnavailable('native_transport_ownership_unproven')
    # A signing auth object or request hook can override SDK header authentication
    # AFTER the comparison. Reject, rather than invoking it or inspecting secrets.
    for candidate in (reference, client):
        transport = candidate._client
        if (candidate.custom_auth is not None or transport._auth is not None
                or transport.event_hooks.get('request')
                or transport.headers != reference._client.headers):
            raise NativeRouteUnavailable('native_transport_ownership_unproven')


def bind_transport(parent, fork):
    """Check constructed AND actual request-local SDK state before evidence dispatch.

    The host builds request-local clients (Anthropic re-reads extra_headers there).
    Checking only config or the fork's initial client misses that second seam.
    Wrappers are instance-local; the host and live parent are never patched.
    """
    if parent.api_mode in ('chat_completions', 'codex_responses'):
        from openai import OpenAI, Omit
        attr, method, sdk = 'client', '_create_request_openai_client', OpenAI
    elif parent.api_mode == 'anthropic_messages':
        from anthropic import Anthropic, Omit
        attr, method, sdk = '_anthropic_client', '_create_request_anthropic_client', Anthropic
    else:
        raise NativeRouteUnavailable('native_transport_ownership_unproven')
    reference = getattr(parent, attr)
    _check_client(reference, getattr(fork, attr), sdk, Omit)
    create = getattr(fork, method)

    def checked(*args, **kwargs):
        client = create(*args, **kwargs)
        try:
            if getattr(parent, attr) is not reference:
                raise NativeRouteUnavailable('native_transport_ownership_unproven')
            _check_client(reference, client, sdk, Omit)
        except Exception:
            # No request was started: return its checked-out slot to the host so
            # normal fork teardown can really close it, not defer to a worker.
            release = (fork._close_request_anthropic_client if attr == '_anthropic_client'
                       else fork._close_request_openai_client)
            release(client, reason='thread_status_transport_rejected')
            raise NativeRouteUnavailable('native_transport_ownership_unproven') from None
        return client

    setattr(fork, method, checked)
