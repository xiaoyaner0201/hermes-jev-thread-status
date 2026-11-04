"""Real-host reorder and literal format checks."""
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest
import yaml
import test_prompt_platform_scope
from test_channel_rules import raw_rules
from thread_status.config import ConfigError, parse

prompt_host = test_prompt_platform_scope.prompt_host


def test_real_host_reorder_and_platform_bytes(prompt_host, tmp_path):
    from hermes_cli.plugins import format_system_prompt_sections
    from agent.system_prompt import _frozen_plugin_prompt_sections
    from types import SimpleNamespace
    raw = raw_rules()
    reordered = deepcopy(raw)
    reordered['channels'].reverse()
    reordered['channels'][0]['parents'].reverse()
    discord, telegram = [], []
    for index, data in enumerate((raw, reordered)):
        path = tmp_path / f'rules{index}.yaml'
        path.write_text(yaml.safe_dump(data, allow_unicode=True))
        for enabled in (False, True):
            manager = prompt_host(vocabulary=path, operations={'enabled': True, 'telegram': {
                'enabled': enabled, 'enroll_chats': ['-1001234567890']}})
            assert list(manager._system_prompt_sections) == ['discord-thread-status.vocabulary']
            for sid in ('one', 'two'):
                sections = manager.render_system_prompt_sections({'platform': 'discord', 'session_id': sid})
                framed = format_system_prompt_sections(sections).encode()
                discord.append(framed)
                agent = SimpleNamespace(platform='discord', session_id=sid, model='synthetic', provider='synthetic')
                assert format_system_prompt_sections(_frozen_plugin_prompt_sections(agent)).encode() == framed
            sections = manager.render_system_prompt_sections({'platform': 'telegram'})
            if enabled:
                assert len(sections) == 1 and sections[0].content == parse(raw).prompt
                telegram.append(format_system_prompt_sections(sections).encode())
            else:
                assert sections == []
    assert len(set(discord)) == 1 and len(set(telegram)) == 1
    print('REORDERED REAL HOST DISCORD SHA256', hashlib.sha256(discord[0]).hexdigest())


@pytest.mark.parametrize('parent', ['abc', '1.2', '+11', ' 11', '11 ', '1e3', '-11', '١١', None, {}, []])
def test_parent_format_is_not_repaired(parent):
    with pytest.raises(ConfigError):
        parse({'channels': [{'parents': [parent]}]})


def test_vendored_base_parser_identity():
    # The review's original archive-equality check was a one-time provenance check,
    # not a repair invariant (the candidate must now change). Keep a portable
    # immutable-source check instead, pinned to the same literal BASE parser.
    data = (Path(__file__).parent / 'fixtures/base_v021_config.py.txt').read_bytes()
    assert hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest() == '1140f0c2c5e04cca34dedcf9e340e046d8aac34d'
