"""Frozen public facade cannot bind endpoint/transport/auth through dispatch.

All credentials below are synthetic fixture values; HTTP is intercepted before
any socket and no service response is fabricated or consumed.
"""
from contextvars import copy_context
import os
import socket

import httpx
import pytest
import yaml

from thread_status.native_titles import NativeRouteUnavailable, NativeTitles, TitleSnapshot
from test_tail_titles import vocabulary

pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='frozen host required')


class Intercepted(BaseException):
    pass


@pytest.fixture
def route(tmp_path, monkeypatch):
    from agent.auxiliary_client import set_runtime_main, reset_runtime_main, shutdown_cached_clients
    from agent.plugin_llm import PluginLlm
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    owner = 'http://127.0.0.1:18101/v1'
    config = {
        'model': {'provider': 'custom:parent', 'default': 'codex/synthetic-model', 'base_url': owner},
        'custom_providers': [{'name': 'parent', 'base_url': owner, 'api_key': 'SYNTHETIC-BOUND-OWNER',
                              'api_mode': 'chat_completions', 'model': 'codex/synthetic-model'}],
        'auxiliary': {'title_generation': {'model_upgrade_enabled': False}},
        'plugins': {'entries': {'discord-thread-status': {'llm': {
            'allow_provider_override': True, 'allowed_providers': ['custom:parent'],
            'allow_model_override': True, 'allowed_models': ['codex/synthetic-model']}}}}}
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.safe_dump(config))
    attempted = []

    def no_network(*args, **kwargs):
        raise AssertionError('No socket or DNS permitted in ownership tests')

    async def intercept(self, request, **kwargs):
        attempted.append(str(request.url))
        raise Intercepted()

    monkeypatch.setattr(socket.socket, 'connect', no_network)
    monkeypatch.setattr(socket.socket, 'connect_ex', no_network)
    monkeypatch.setattr(socket, 'getaddrinfo', no_network)
    monkeypatch.setattr(httpx.AsyncClient, 'send', intercept)
    token = set_runtime_main('custom:parent', 'codex/synthetic-model', base_url=owner,
                             api_key='SYNTHETIC-BOUND-OWNER', api_mode='chat_completions', session_id='sid')
    llm = PluginLlm(plugin_id='discord-thread-status')
    try:
        yield NativeTitles(None, llm, tmp_path), llm, config, path, attempted, owner
    finally:
        reset_runtime_main(token)
        shutdown_cached_clients()


@pytest.mark.asyncio
async def test_unchanged_route_positive_facade_control_is_intercepted_before_socket(route):
    _, llm, _, _, attempted, owner = route
    # A control, NOT native title dispatch: the public facade itself is usable.
    # It resolves this unchanged synthetic route correctly, but provides no way
    # for NativeTitles to require this endpoint/auth identity atomically.
    with pytest.raises(Intercepted):
        await llm.acomplete([{'role': 'user', 'content': 'SYNTHETIC route control only'}],
                            provider='custom:parent', model='codex/synthetic-model', task=None, timeout=1)
    assert attempted == [owner + '/chat/completions']


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['unchanged', 'endpoint', 'auth', 'transport', 'during_dispatch'])
@pytest.mark.parametrize('operation', ['generate', 'assess'])
async def test_native_route_rejection_precedes_any_facade_or_http_request(route, monkeypatch, caplog,
                                                                        change, operation):
    titles, llm, config, path, attempted, _ = route
    entry = config['custom_providers'][0]
    if change == 'endpoint':
        entry['base_url'] = 'http://127.0.0.1:18102/v1'
    elif change == 'auth':
        entry['api_key'] = 'SYNTHETIC-CHANGED-ACCOUNT'
    elif change == 'transport':
        entry['api_mode'] = 'codex_responses'
    path.write_text(yaml.safe_dump(config))
    dispatches = []
    original = llm.acomplete

    async def dispatch(*args, **kwargs):
        dispatches.append(True)
        if change == 'during_dispatch':
            # This trap would defeat any label/endpoint preflight check that
            # subsequently dispatches through the mutable public resolver.
            entry['base_url'] = 'http://127.0.0.1:18102/v1'
            entry['api_key'] = 'SYNTHETIC-CHANGED-ACCOUNT'
            path.write_text(yaml.safe_dump(config))
        return await original(*args, **kwargs)

    monkeypatch.setattr(llm, 'acomplete', dispatch)
    state = {'base_title': 'Business [42]', 'request': {'text': 'SYNTHETIC request'}, 'events': []}
    with pytest.raises(NativeRouteUnavailable, match='^native_bound_route_unavailable$'):
        if operation == 'generate':
            await titles.generate('sid', TitleSnapshot('Business [42]', 'derived'), state, copy_context())
        else:
            await titles.assess('sid', state, copy_context(), vocabulary().route('assistant_message').candidates, True)
    assert not dispatches and not attempted
    assert 'SYNTHETIC-BOUND-OWNER' not in caplog.text
    assert 'SYNTHETIC-CHANGED-ACCOUNT' not in caplog.text
    assert 'api_key' not in str(state)
