"""F8 must not turn the output gate into a blanket transport retry ban."""
from copy import deepcopy
import json
import os

import httpx
import pytest

import test_cache_parity_fork
from test_cache_parity_fork import bound, state
from thread_status.native_titles import NativeRouteUnavailable

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')
live = test_cache_parity_fork.live


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [('transient_503', 2), ('repeated_503', 3), ('401', 1)])
async def test_transport_retries_keep_exact_bound_route(live, monkeypatch, failure, expected):
    parent, titles, captured, *_ = live
    from tools.registry import registry
    attempts, forbidden = [], []
    monkeypatch.setattr(registry, 'dispatch', lambda *a, **k: forbidden.append(True))
    monkeypatch.setattr('agent.auxiliary_client.call_llm', lambda *a, **k: forbidden.append(True))
    original_send = httpx.Client.send

    def send(client, request, **kwargs):
        if request.method != 'POST':
            return original_send(client, request, **kwargs)
        attempts.append((str(request.url), json.loads(request.content), dict(request.headers)))
        if failure == 'transient_503' and len(attempts) > 1:
            return original_send(client, request, **kwargs)
        status = 401 if failure == '401' else 503
        return httpx.Response(status, json={'error': {'message': 'SYNTHETIC transport failure',
                                                     'type': 'synthetic'}}, request=request)

    monkeypatch.setattr(httpx.Client, 'send', send)
    before = deepcopy(parent._session_messages)
    with bound(live) as context:
        if failure == 'transient_503':
            assert await titles.generate('sid', None, state(), context) == 'Business [42] new topic'
        else:
            with pytest.raises((NativeRouteUnavailable, TimeoutError)):
                await titles.generate('sid', None, state(), context)
    assert len(attempts) == expected and not forbidden
    assert len(captured) == (1 if failure == 'transient_503' else 0)
    assert all(url == 'https://bound.invalid/v1/chat/completions' for url, _, _ in attempts)
    assert all(body['messages'] == attempts[0][1]['messages'] for _, body, _ in attempts)
    assert all(body.get('tools', []) == parent.tools for _, body, _ in attempts)
    assert all(headers['authorization'] == 'Bearer SYNTHETIC' for _, _, headers in attempts)
    assert parent._session_messages == before
