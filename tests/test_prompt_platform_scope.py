"""Real pinned host discovery/render/freeze; no bot, provider or plugin-dir writes."""
import builtins
import hashlib
import os
from pathlib import Path
import socket
from types import MappingProxyType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = 'discord-thread-status'
SECTION = PLUGIN + '.vocabulary'
pytestmark = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')


@pytest.fixture
def prompt_host(tmp_path, monkeypatch):
    from hermes_cli import config, plugins

    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.chdir(tmp_path)
    managers = []

    def load(*, enabled=True, operations=None, vocabulary=None):
        settings = {'vocabulary_file': str(vocabulary or ROOT / 'examples/discord.yaml'),
                    'operations': {'enabled': True} if operations is None else operations}
        cfg = {'plugins': {'enabled': [PLUGIN] if enabled else [],
                           'entries': {PLUGIN: {'settings': settings}}}}
        monkeypatch.setattr(config, 'load_config', lambda *a, **kw: cfg)
        monkeypatch.setattr(plugins, 'load_config_readonly', lambda: cfg)
        manager = plugins.PluginManager()
        managers.append(manager)
        # Discover the real worktree read-only; do not copy/install a plugin directory.
        manifest = plugins.PluginManifest(name=PLUGIN, source='user', path=str(ROOT))
        monkeypatch.setattr(manager, '_collect_directory_manifests', lambda: [manifest])
        monkeypatch.setattr(manager, '_scan_entry_points', lambda: [])
        monkeypatch.setattr(plugins, 'get_plugin_manager', lambda: manager)
        manager.discover_and_load()
        if enabled:
            loaded = manager._plugins[PLUGIN]
            assert loaded.enabled and not loaded.error, loaded.error
        return manager

    yield load
    for manager in reversed(managers):
        manager.unload()


@pytest.mark.parametrize('platform', ['cli', 'tui', 'cron', 'telegram', '',
                                      'gateway_hygiene', 'subagent', None])
def test_non_target_prompt_absent_without_warning(prompt_host, platform, caplog):
    from agent.system_prompt import _frozen_plugin_prompt_sections, _plugin_session_info
    from hermes_cli.plugins import format_system_prompt_sections, render_system_prompt_sections
    from thread_status.integration import HOOKS

    manager = prompt_host()
    # Registration is deliberately unchanged in CLI/internal processes.
    assert set(manager._hooks) == {*HOOKS, 'pre_gateway_dispatch'}
    assert manager.get_platform_handler_factories('discord')
    agent = SimpleNamespace(session_id='synthetic', model='synthetic', provider='synthetic',
                            platform=platform)
    info = _plugin_session_info(agent)
    assert set(info) == {'session_id', 'model', 'provider', 'platform', 'profile_name', 'cwd'}
    assert info['platform'] == (platform or '')
    caplog.clear()
    assert render_system_prompt_sections(info) == []
    frozen = _frozen_plugin_prompt_sections(agent)
    assert frozen == ()
    assert format_system_prompt_sections(frozen) == ''
    assert _frozen_plugin_prompt_sections(agent) is frozen
    assert not caplog.records


def test_discord_bytes_match_base_static_registration_and_freeze(prompt_host):
    from agent.system_prompt import _frozen_plugin_prompt_sections, _plugin_session_info
    from hermes_cli.plugins import (PluginContext, PluginManager, PluginManifest,
                                    format_system_prompt_sections, render_system_prompt_sections)
    from thread_status.config import load

    manager = prompt_host()
    prompt = load(ROOT / 'examples/discord.yaml').prompt
    # BASE_SHA a600636 registered exactly this static prompt with the same host API.
    baseline = PluginManager()
    ctx = PluginContext(PluginManifest(name=PLUGIN), baseline)
    ctx.register_system_prompt_section(SECTION, prompt, max_chars=4000)
    try:
        agent = SimpleNamespace(session_id='synthetic', model='synthetic', provider='synthetic',
                                platform='discord')
        info = _plugin_session_info(agent)
        expected = baseline.render_system_prompt_sections(info)
        actual = render_system_prompt_sections(info)
        assert actual == expected
        assert len(actual) == 1 and actual[0].content == prompt
        assert manager._system_prompt_sections[SECTION].max_chars == 4000
        expected_bytes = format_system_prompt_sections(expected).encode('utf-8')
        assert len(expected_bytes) == 3743
        assert hashlib.sha256(expected_bytes).hexdigest() == '15354285005bb00e0e9bc229fb19627acf011a0b29b08a03d0a7a9f527568997'
        assert format_system_prompt_sections(actual).encode('utf-8') == expected_bytes
        frozen = _frozen_plugin_prompt_sections(agent)
        assert format_system_prompt_sections(frozen).encode('utf-8') == expected_bytes
        assert _frozen_plugin_prompt_sections(agent) is frozen
        (ROOT / '.artifacts/prompt-scope-static-base-section.txt').write_bytes(expected_bytes)
        print(f'Discord section: chars={len(prompt)}, framed_utf8_bytes={len(expected_bytes)}, '
              f'sha256={hashlib.sha256(expected_bytes).hexdigest()}')
    finally:
        baseline.unload()


@pytest.mark.parametrize('mode', ['plugin_flag_off', 'operations_default_off', 'operations_disabled'])
def test_disabled_prompt_absent(prompt_host, mode):
    from agent.system_prompt import _frozen_plugin_prompt_sections
    from hermes_cli.plugins import render_system_prompt_sections

    manager = prompt_host(enabled=mode != 'plugin_flag_off',
                          operations={} if mode == 'operations_default_off' else {'enabled': False})
    assert not manager._system_prompt_sections
    assert not manager._hooks
    for platform in ('discord', 'cli', 'cron'):
        assert render_system_prompt_sections({'platform': platform}) == []
        assert _frozen_plugin_prompt_sections(SimpleNamespace(platform=platform)) == ()


def test_callable_is_pure_frozen_lookup(prompt_host, monkeypatch):
    manager = prompt_host()
    section = manager._system_prompt_sections[SECTION]
    prompt = manager._plugins[PLUGIN].module.thread_status.integration.runtime.config.prompt
    assert callable(section.content)

    def forbidden(*args, **kwargs):
        raise AssertionError('Prompt callable must not perform I/O or reload config')

    with monkeypatch.context() as guard:
        guard.setattr(builtins, 'open', forbidden)
        guard.setattr(Path, 'open', forbidden)
        guard.setattr(socket.socket, 'connect', forbidden)
        guard.setattr(socket, 'getaddrinfo', forbidden)
        from hermes_cli import config, plugins
        guard.setattr(config, 'load_config', forbidden)
        guard.setattr(plugins, 'load_config_readonly', forbidden)
        for platform in ('discord', 'cli', 'tui', 'cron', 'telegram', '', 'gateway_hygiene', 'subagent'):
            info = MappingProxyType({'platform': platform})
            assert section.content(info) == (prompt if platform == 'discord' else '')
        assert section.content(MappingProxyType({})) == ''


def test_oversized_prompt_still_rejected(prompt_host, tmp_path):
    import yaml

    vocabulary = tmp_path / 'oversized.yaml'
    vocabulary.write_text(yaml.safe_dump({'prefixes': [
        {'display': f'[{i}]', 'description': 'x' * 2000} for i in range(2)]}))
    with pytest.raises(AssertionError, match='4000 characters; vocabulary exceeds it'):
        prompt_host(vocabulary=vocabulary)


def test_telegram_target_gets_prompt_only_when_enabled(prompt_host):
    from hermes_cli.plugins import render_system_prompt_sections

    chat = '-1001234567890'
    prompt_host(operations={'enabled': True, 'telegram': {'enabled': True, 'enroll_chats': [chat]}})
    present = {p for p in ('discord', 'telegram', 'cli', 'cron', 'tui', 'subagent', '')
               if [s for s in render_system_prompt_sections({'platform': p}) if s.id == SECTION]}
    assert present == {'discord', 'telegram'}


def test_telegram_target_absent_when_disabled(prompt_host):
    from hermes_cli.plugins import render_system_prompt_sections

    prompt_host(operations={'enabled': True, 'telegram': {'enabled': False}})
    assert not [s for s in render_system_prompt_sections({'platform': 'telegram'}) if s.id == SECTION]


def test_channels_real_render_twice_and_register_twice(prompt_host, tmp_path):
    import yaml
    from hermes_cli.plugins import format_system_prompt_sections
    from thread_status.config import parse
    from test_channel_rules import raw_rules

    raw = raw_rules()
    path = tmp_path / 'channels.yaml'
    path.write_text(yaml.safe_dump(raw, allow_unicode=True))
    renders = []
    for _ in range(2):
        manager = prompt_host(vocabulary=path, operations={'enabled': True,
            'telegram': {'enabled': True, 'enroll_chats': ['-1001234567890']}})
        assert list(manager._system_prompt_sections) == [SECTION]
        for sid in ('one', 'two'):
            sections = manager.render_system_prompt_sections({'platform': 'discord', 'session_id': sid})
            assert len(sections) == 1 and sections[0].content == parse(raw).discord_prompt
            renders.append(format_system_prompt_sections(sections).encode())
        telegram = manager.render_system_prompt_sections({'platform': 'telegram'})
        assert telegram[0].content == parse(raw).prompt
        rt = manager._plugins[PLUGIN].module.thread_status.integration.runtime
        assert not rt.telegram.config.channels
    assert len(set(renders)) == 1


def test_channels_addendum_budget_rejected_by_register(prompt_host, tmp_path):
    import yaml
    from thread_status.config import parse
    raw = {'prefixes': [], 'channels': [{'parents': ['11'], 'prefixes': [
        {'display': f'[{i}]', 'description': 'x' * 2000} for i in range(2)]}]}
    assert len(parse(raw).prompt) < 4000
    path = tmp_path / 'channel-budget.yaml'
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(AssertionError, match='4000 characters; vocabulary exceeds it'):
        prompt_host(vocabulary=path)
