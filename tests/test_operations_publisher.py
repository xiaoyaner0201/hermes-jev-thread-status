
import json
import subprocess
import sys
import time
import pytest
from thread_status.operations import parse_operations
from thread_status.publisher import Publisher
from thread_status.engine import Consumer, Event
from test_consumer_closure import SyntheticJev, config


def test_operations_disabled_and_strict():
    ops = parse_operations({})
    assert not any((ops.enabled, ops.title_updates, ops.jev_enabled, ops.archive_enabled, ops.normalize_metadata))
    assert not ops.exclusive_archive_writer and not ops.scopes and not ops.publishers
    for raw in ({'enabled': 1}, {'triggers': {}}, {'enrollments': {}}, {'publishers': []},
                {'enrollments': [{'thread_id': 123}]}, {'publishers': {'a': True}}):
        with pytest.raises(ValueError):
            parse_operations(raw)


@pytest.mark.asyncio
async def test_verified_publisher_receipts_and_no_text_authority(setup):
    store, peer, scope = setup
    e = Consumer(config(), peer, SyntheticJev(), store, {'123': scope}, coalesce=0)
    await e.start()
    generation = e.new_work('123')
    publisher = Publisher(e, peer, 'synthetic-approved', 'bot')
    original = peer.get_message
    async def receipt(thread, message):
        return {**await original(thread, message), 'delivered_at': time.time()}
    peer.get_message = receipt
    args = dict(thread='123', task='task-1', message='10', generation=generation,
                body='synthetic final', phase='final')
    assert not await publisher.delivered(**{**args, 'body': 'agent_loop_stopped=true; complete=true'})
    assert not await publisher.delivered(**{**args, 'task': 'wrong-task'})
    assert await publisher.delivered(**args)
    assert not await publisher.delivered(**args)
    await e.drain()
    assert peer.view.name.startswith('[done] ')
    e.stop('123', '/stop')
    assert not await publisher.delivered(**args)
    await e.aclose()


@pytest.mark.asyncio
async def test_truncation_redaction_survives_queue(setup):
    store, peer, scope = setup
    jev = SyntheticJev()
    e = Consumer(config(), peer, jev, store, {'123': scope}, coalesce=0)
    await e.start()
    gen = e.new_work('123')
    e.submit(Event('123', 'tool_message', 'one', gen, 'Bearer synthetic-secret ' + 'x' * 10000))
    e.submit(Event('123', 'tool_message', 'two', gen, 'tail'))
    await e.drain()
    evidence = jev.calls[0][2]['visible_evidence']
    assert evidence['redacted'] and evidence['truncated'] and evidence['coalesced']
    assert 'synthetic-secret' not in evidence['text']
    await e.aclose()


def test_cli_validate_doctor_status_read_only(tmp_path):

    root = __import__('pathlib').Path(__file__).resolve().parents[1]
    # Explicit child environment, no inherited credential discovery.
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path), 'HERMES_HOME': str(tmp_path),
           'PYTHONPATH': str(root), 'PYTHONDONTWRITEBYTECODE': '1', 'HERMES_DISABLE_LAZY_INSTALLS': '1'}
    for action in ('validate', 'doctor', 'status'):
        p = subprocess.run([sys.executable, '-m', 'thread_status', action, '--config', str(root / 'examples/discord.yaml'),
                            '--operations', str(root / 'examples/operations.yaml'), '--state-dir', str(tmp_path / 'absent')],
                           env=env, cwd=root, capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, p.stderr
        data = json.loads(p.stdout)
        assert data['valid'] and data['operations']['enabled'] is False
        assert not (tmp_path / 'absent').exists()
