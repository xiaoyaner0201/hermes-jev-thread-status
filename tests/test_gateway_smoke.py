"""Native E2E: real gateway process + real Discord SDK + LABELLED SYNTHETIC peers.

No direct ctx/callback invocation. Only loopback sockets are allowed in the child.
"""
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import pytest
import yaml

HOST = os.getenv('HERMES_SOURCE')
pytestmark = pytest.mark.skipif(not HOST, reason='explicit frozen host required')
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('busy_mode,dynamic', [('interrupt', False), ('steer', False),
                                             ('queue', False), ('reuse', False), ('interrupt', True)])
def test_real_gateway_synthetic_discord_and_provider(tmp_path, busy_mode, dynamic):
    from tests.fakes.platforms.discord_standin import DiscordStandin, GUILD_ID
    from tests.fakes.platforms._standin import wait_until
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall, StallMidStream
    class SyntheticThreadDiscord(DiscordStandin):
        def _r_get_channel(self, params):
            # The host stand-in returns its mutable channel dict. Freeze GET
            # evidence at response time, otherwise a later PATCH rewrites history.
            import copy
            status, body = super()._r_get_channel(params)
            return status, copy.deepcopy(body)

        def _r_edit_channel(self, params):
            import copy
            status, body = super()._r_edit_channel(params)
            return status, copy.deepcopy(body)

        def _guild_payload(self):
            payload = super()._guild_payload()
            # Discord GUILD_CREATE represents threads in threads[], not channels[].
            payload['threads'] = [c for c in payload['channels'] if c['type'] in (10, 11, 12)]
            payload['channels'] = [c for c in payload['channels'] if c['type'] not in (10, 11, 12)]
            return payload
    peer = SyntheticThreadDiscord()
    parent, thread, user = '1300000000000000001', '1400000000000000001', '200000000000000111'
    peer.add_text_channel(parent, 'synthetic-parent')
    peer.user(user)['_in_guild'] = True
    # Official local test peer owns this synthetic state, not a production Discord thread.
    peer._make_thread(parent, thread, {'name': ('[已完成] ' if busy_mode == 'reuse' else '') + 'Synthetic Business [42]'})
    home = tmp_path / 'home'
    hermes = home / '.hermes'
    plugin = hermes / 'plugins' / 'discord-thread-status'
    plugin.mkdir(parents=True)
    shutil.copy(ROOT / 'plugin.yaml', plugin)
    shutil.copy(ROOT / '__init__.py', plugin)
    shutil.copytree(ROOT / 'thread_status', plugin / 'thread_status', ignore=shutil.ignore_patterns('__pycache__'))
    # Inject only into this isolated copy, not the host or product runtime.
    clock_file = tmp_path / 'rename-clock'
    clock_file.write_text('1000')
    entry = plugin / '__init__.py'
    entry.write_text(entry.read_text() + '\nfrom .thread_status.engine import Consumer\n'
                     'from synthetic_rename_clock import install\n'
                     f'install(Consumer, {str(clock_file)!r})\n')
    if busy_mode == 'reload':
        entry.write_text(entry.read_text() + '\n_original_register = register\n'
                         'def register(ctx):\n'
                         '    result = _original_register(ctx)\n'
                         '    from synthetic_reload_driver import install\n'
                         '    install(ctx)\n'
                         '    return result\n')
    shutil.copy(ROOT / 'examples/discord.yaml', hermes / 'vocabulary.yaml')
    if busy_mode != 'reuse':
        # Deterministically spend running + final slots without real Jev.
        vocabulary = yaml.safe_load((hermes / 'vocabulary.yaml').read_text())
        for prefix in vocabulary['prefixes']:
            prefix['triggers']['assistant_message'] = 'direct' if prefix['display'] == '[需反馈]' else 'off'
        (hermes / 'vocabulary.yaml').write_text(yaml.safe_dump(vocabulary, allow_unicode=True))
    if busy_mode == 'reuse':
        vocabulary = yaml.safe_load((hermes / 'vocabulary.yaml').read_text())
        vocabulary['auto_title'] = False
        vocabulary['triggers']['user_message'] = False
        for prefix in vocabulary['prefixes']:
            for kind in ('user_message', 'tool_message', 'assistant_message'):
                prefix['triggers'][kind] = 'off'
            if prefix['display'] == '[执行中]':
                prefix['triggers']['tool_message'] = 'direct'
            if prefix['display'] == '[已完成]':
                prefix['triggers']['assistant_message'] = 'direct'
        (hermes / 'vocabulary.yaml').write_text(yaml.safe_dump(vocabulary, allow_unicode=True))
    logs = ROOT / '.artifacts' / 'native-gateway' / (busy_mode + ('-dynamic' if dynamic else ''))
    logs.mkdir(parents=True, exist_ok=True)
    stdout_path = logs / 'gateway.log'
    socket_tmp = ROOT / '.t'
    socket_tmp.mkdir(exist_ok=True)
    proc = None
    slow_entered, slow_release = threading.Event(), threading.Event()
    def synthetic_reply(record):
        body = record['body']
        users = [m for m in body.get('messages', []) if m.get('role') == 'user']
        if users and '[in:slow]' in str(users[-1].get('content')):
            slow_entered.set()
            return StallMidStream(text='SYNTHETIC SLOW VISIBLE ' + 'x' * 600, after_chars=500, seconds=15)
        messages = body.get('messages', [])
        last_user = max((i for i, m in enumerate(messages) if m.get('role') == 'user'), default=-1)
        if (body.get('tools') and users and any(tag in str(users[-1].get('content')) for tag in ('[in:one]', '[in:two]'))
                and not any(m.get('role') == 'tool' for m in messages[last_user + 1:])):
            return ToolCall('terminal', {'command': "printf 'SYNTHETIC native tool completion'"})
        if busy_mode == 'reuse' and users and any(tag in str(users[-1].get('content')) for tag in ('[in:one]', '[in:two]')):
            # First turn can PATCH; the second turn must still select its tool
            # status even when the real two-rename budget defers the projection.
            wait_until(lambda: (peer.channels[thread]['name'].startswith('[执行中]')
                       or json.loads(status_file.read_text())['diagnostics'].get('status_selected_tool_message', 0) >= 2),
                       'tool status selection before synthetic final', timeout=10)
        return Text('LABELLED SYNTHETIC final; no real inference')
    provider = FakeLLMServer(script=synthetic_reply, default_text='LABELLED SYNTHETIC final; no real inference',
                             aux=synthetic_reply, api_key='SYNTHETIC-ONLY')
    peer.start()
    provider.start()
    try:
        cfg = {
            'model': {'provider': 'custom:synthetic', 'default': 'codex/synthetic-model', 'base_url': provider.base_url,
                      'api_mode': 'chat_completions', 'context_length': 128000},
            'custom_providers': [{'name': 'synthetic', 'base_url': provider.base_url, 'api_key': 'SYNTHETIC-ONLY',
                                  'api_mode': 'chat_completions'}],
            'fallback_model': None,
            'agent': {'api_max_retries': 0}, 'updates': {'check': False},
            'streaming': {'enabled': True, 'edit_interval': .3},
            'display': {'busy_input_mode': 'interrupt' if busy_mode in ('reuse', 'reload') else busy_mode, 'platforms': {'discord': {'streaming': True}}},
            'telemetry': {'shared_metrics': {'enabled': False, 'send': False, 'offer_version': 1}},
            'approvals': {'mode': 'manual', 'destructive_slash_confirm': False},
            'platforms': {'discord': {'enabled': True, 'extra': {'require_mention': False, 'auto_thread': False,
                                                                'history_backfill': False, 'slash_commands': False}}},
            'platform_toolsets': {'discord': ['terminal']},
            'plugins': {'enabled': ['discord', 'discord-thread-status'],
                        'entries': {'discord-thread-status': {'settings': {
                            'vocabulary_file': str(hermes / 'vocabulary.yaml'),
                            'operations': {'enabled': True, 'title_updates': True, 'normalize_metadata': True,
                                           'enrollments': [{'thread_id': thread, 'guild_id': GUILD_ID, 'parent_id': parent,
                                                            'task_id': 'synthetic-task', 'kind': 'task', 'keep_open': True}]}}}}}}
        if dynamic:
            operations = cfg['plugins']['entries']['discord-thread-status']['settings']['operations']
            operations['enrollments'] = []
            operations['enroll_parents'] = [parent]
        (hermes / 'config.yaml').write_text(yaml.safe_dump(cfg))
        env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(home), 'HERMES_HOME': str(hermes),
               'PYTHONPATH': str(ROOT / 'scripts/synthetic_site') + os.pathsep + str(HOST),
               'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1', 'HERMES_DISABLE_LAZY_INSTALLS': '1',
               'HERMES_GATEWAY_LOCK_DIR': str(tmp_path / 'gateway-lock'), 'HERMES_STATE_DB_GUARD_BYPASS': '1',
               'HERMES_GATEWAY_MAX_STARTS': '0', 'TMPDIR': str(socket_tmp), 'TZ': 'UTC', 'LANG': 'C.UTF-8',
               'DISCORD_BOT_TOKEN': peer.token, 'DISCORD_ALLOWED_USERS': user,
               'DISCORD_TEXT_BATCH_DELAY_SECONDS': '0', 'DISCORD_TEXT_BATCH_SPLIT_DELAY_SECONDS': '0',
               'HERMES_STANDIN_DISCORD_API': peer.api_base, 'HERMES_STANDIN_DISCORD_GATEWAY': peer.gateway_url,
               'AWS_EC2_METADATA_DISABLED': 'true', 'OPENAI_API_KEY': 'SYNTHETIC-ONLY'}
        with stdout_path.open('w') as log:
            proc = subprocess.Popen([sys.executable, '-m', 'gateway.run'], cwd=home,
                                    env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        def details():
            text = stdout_path.read_text(errors='replace')
            runtime_log = hermes / 'logs/gateway.log'
            return text[-10000:] + (runtime_log.read_text(errors='replace')[-10000:] if runtime_log.exists() else '')
        wait_until(lambda: peer.sessions() or proc.poll() is not None, 'synthetic SDK connection', timeout=70, on_timeout=details)
        assert proc.poll() is None, details()
        status_file = hermes / 'plugin_data/discord-thread-status/status.json'
        wait_until(status_file.is_file, 'plugin native factory', timeout=30, on_timeout=details)
        if busy_mode == 'reload':
            (hermes / 'synthetic-reload.request').touch()
            transcript = hermes / 'synthetic-reload.json'
            wait_until(transcript.is_file, 'three real manager force reloads', timeout=60, on_timeout=details)
            recovery = json.loads(transcript.read_text())
            (logs / 'reload-transcript.json').write_text(json.dumps(recovery, indent=2))
            assert 'error' not in recovery, recovery
            assert recovery['events'] == [], recovery
            assert len(recovery['rows']) == 3
            for row in recovery['rows']:
                assert row['fresh'] and row['old_closed'] and row['old_store_closed'] and row['wired_unchanged'], row
                assert row['old_listeners'] == 0 and row['fresh_listeners'] == row['native_product_listeners'] == 5, row
                assert row['diagnostics']['reload_recovery_started'] == 1, row
        # Refused user must not drive title changes. SDK may still cancel closure safely.
        peer.inbound_message(thread, '200000000000000222', 'SYNTHETIC refused user')
        peer.inbound_message(thread, user, 'SYNTHETIC admitted request [in:one]')
        wait_until(lambda: any(c.params.get('name', '').startswith('[执行中] ') for c in peer.calls_of('edit_channel')), 'real native title PATCH', timeout=70, on_timeout=details)
        wait_until(lambda: bool(provider.requests), 'loopback synthetic provider request', timeout=70, on_timeout=details)
        wait_until(lambda: any('LABELLED SYNTHETIC final' in v.text for v in peer.visible(thread)),
                   'real delivered synthetic assistant', timeout=70, on_timeout=details)
        assert peer.channels[parent]['name'] == 'synthetic-parent'
        edits = peer.calls_of('edit_channel')
        assert any(c.params.get('name', '').startswith('[执行中] ') for c in edits), peer.describe()
        assert all('archived' not in c.params for c in edits)
        if busy_mode == 'reload':
            first = edits[0]
            wait_until(lambda: any(c.at > first.at and c.response.get('name') == first.params.get('name')
                       for c in peer.calls_of('get_channel')), 'recovered status PATCH + GET', timeout=15, on_timeout=details)
        assert provider.requests, details()
        # The model gets the plugin's fixed vocabulary. Its generated final isn't promoted to delivery proof.
        wait_until(lambda: json.loads(status_file.read_text())['diagnostics'].get('native_assistant_message', 0) >= 1,
                   'accepted real host final producer', timeout=30, on_timeout=details)
        status = json.loads(status_file.read_text())
        assert not status['candidates']
        assert status['diagnostics'].get('native_turn_bound', 0) >= 1
        assert status['diagnostics'].get('native_assistant_message', 0) >= 1
        assert status['diagnostics'].get('native_tool_message', 0) >= 1
        if dynamic:
            assert status['dynamic_threads'] == 1
            assert status['diagnostics']['enroll_dynamic'] == 1
        if busy_mode != 'reuse':
            wait_until(lambda: peer.channels[thread]['name'] == '[需反馈] Synthetic Business [42]',
                       'synthetic final spends second rename', timeout=30, on_timeout=details)
        if busy_mode == 'reuse':
            wait_until(lambda: peer.channels[thread]['name'].startswith('[已完成]'), 'first final direct classification', timeout=30, on_timeout=details)
            peer.inbound_message(thread, user, 'SYNTHETIC consecutive normal request [in:two]')
            wait_until(lambda: json.loads(status_file.read_text())['diagnostics'].get('native_assistant_message', 0) >= 2,
                       'second normal turn final', timeout=70, on_timeout=details)
            status = json.loads(status_file.read_text())
            assert status['diagnostics'].get('native_reused_agent_turn', 0) >= 1, status
            assert status['diagnostics'].get('native_empty_raw_id_bound', 0) >= 1, status
            assert status['diagnostics'].get('native_tool_message', 0) == 2, status
            assert status['diagnostics'].get('status_selected_tool_message', 0) == 2, status
            assert status['diagnostics'].get('status_selected_assistant_message', 0) == 2, status
            assert peer.channels[thread]['name'].startswith('[已完成]')
            wait_until(lambda: json.loads(status_file.read_text())['renames']['pending_count'] == 1,
                       'second turn deferred projection', timeout=10, on_timeout=details)
            assert len([c for c in peer.calls_of('edit_channel') if 'name' in c.params]) == 2
        peer.inbound_message(thread, user, 'SYNTHETIC slow request [in:slow]')
        assert slow_entered.wait(timeout=30), details()
        wait_until(lambda: any('SYNTHETIC SLOW VISIBLE' in v.text for v in peer.visible(thread)),
                   'real active streaming stage before stop', timeout=20, on_timeout=details)
        peer.inbound_message(thread, user, 'SYNTHETIC busy follow-up [in:busy]')
        peer.inbound_message(thread, user, '/stop ignored-arguments' if busy_mode == 'reuse' else '/stop')
        wait_until(lambda: json.loads(status_file.read_text())['diagnostics'].get('canonical_stop_confirmed', 0) >= 1,
                   'real busy stop effect producer', timeout=30, on_timeout=details)
        def pending_stop():
            report = json.loads(status_file.read_text())
            pending = report['renames']['threads'].get(thread, {})
            return report if pending.get('status') == '[已暂停]' and pending.get('kind') == 'command' else None
        stop_report = wait_until(pending_stop, 'canonical stop pending projection', timeout=20, on_timeout=details)
        pending = stop_report['renames']['threads'][thread]
        assert pending['generation'] == pending['current_generation']
        assert pending['blocked'] is False and pending['scheduled'] is True
        assert math.isfinite(pending['due']) and pending['due'] == 1600
        assert stop_report['diagnostics']['rename_budget_exhausted'] >= 1
        assert stop_report['diagnostics']['status_selected_command'] >= 1
        paused_name = '[已暂停] Synthetic Business [42]'
        assert not any(c.params.get('name') == paused_name for c in peer.calls_of('edit_channel'))
        clock_file.with_suffix('.tmp').write_text(str(pending['due']))
        clock_file.with_suffix('.tmp').replace(clock_file)
        paused_patch = wait_until(lambda: next((c for c in peer.calls_of('edit_channel')
                                 if c.params.get('name') == paused_name), None),
                                 'exact paused name PATCH at budget reopen', timeout=20, on_timeout=details)
        wait_until(lambda: any(c.at > paused_patch.at and c.response.get('name') == paused_name
                   for c in peer.calls_of('get_channel')),
                   'independent paused name GET readback', timeout=20, on_timeout=details)
        wait_until(lambda: json.loads(status_file.read_text())['renames']['pending_count'] == 0,
                   'stop readback settled before new', timeout=20, on_timeout=details)
        assert peer.channels[thread]['name'] == paused_name
        assert json.loads(status_file.read_text())['diagnostics']['cold_human_admission'] == (3 if busy_mode == 'reuse' else 2)
        slow_release.set()
        peer.inbound_message(thread, user, '/new')
        wait_until(lambda: json.loads(status_file.read_text())['diagnostics'].get('session_reset_observed', 0) >= 1,
                   'real new/reset invalidation producer', timeout=30, on_timeout=details)
        peer.inbound_message(thread, user, '/reset')
        wait_until(lambda: json.loads(status_file.read_text())['diagnostics'].get('session_reset_observed', 0) >= 2,
                   'real reset alias invalidation producer', timeout=30, on_timeout=details)
        status = json.loads(status_file.read_text())
        # Count after the proven stop PATCH/readback, not the pre-stop snapshot.
        edits = peer.calls_of('edit_channel')
        assert len(edits) == 3  # running + final + budget-reopened stop
        (logs / 'evidence.json').write_text(json.dumps({'label': 'SYNTHETIC ONLY', 'title': peer.channels[thread]['name'],
            'discord_patch_count': len(edits), 'provider_request_count': len(provider.requests),
            'title_http': [{'method': c.method, 'at': c.at, 'params': c.params,
                            'response_name': c.response.get('name') if isinstance(c.response, dict) else None}
                           for c in peer.calls if c.method in ('edit_channel', 'get_channel')],
            'native_status': status}, ensure_ascii=False, indent=2))
    finally:
        slow_release.set()
        if proc:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=10)
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        peer.stop()
        provider.stop()
        if provider._thread:
            provider._thread.join(timeout=5)
    runtime_log = hermes / 'logs/gateway.log'
    shutdown_log = runtime_log.read_text(errors='replace')
    shutil.copy(runtime_log, logs / 'runtime.log')
    # Frozen host deliberately exits 1 on signal shutdown, to let service managers revive it.
    assert proc.returncode == 1 and 'signal-initiated shutdown without restart request' in shutdown_log
    assert 'Gateway stopped (total teardown' in shutdown_log
    assert not any('SYNTHETIC refused user' in json.dumps(r['body']) for r in provider.requests)
    assert all(r['body'].get('model') == 'codex/synthetic-model' for r in provider.requests)
    from thread_status.config import load
    stable_vocabulary = load(hermes / 'vocabulary.yaml').prompt
    bodies = [r['body'] for r in provider.requests]
    (logs / 'synthetic-provider-bodies.json').write_text(json.dumps(bodies, ensure_ascii=False, indent=2))
    # Frozen Codex Chat transport maps the main system row to developer; the host's
    # independent session-title auxiliary request uses a different system rubric.
    main_requests = [body for body in bodies if any(m.get('role') == 'developer' for m in body.get('messages', []))
                     and any(m.get('role') == 'user' and '[in:' in str(m.get('content')) for m in body.get('messages', []))]
    assert len(main_requests) >= 2
    for body in main_requests:
        system = '\n'.join(m.get('content', '') for m in body.get('messages', []) if m.get('role') in ('system', 'developer'))
        assert system.count(stable_vocabulary) == 1
    def process_group_gone():
        try:
            os.killpg(proc.pid, 0)
            return False
        except ProcessLookupError:
            return True
    wait_until(process_group_gone, 'no synthetic gateway process-group residue', timeout=5)
