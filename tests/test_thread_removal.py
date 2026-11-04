"""Thread-local removal authority; real consumers/hooks, synthetic peers only."""
from copy import deepcopy
from dataclasses import replace
import os
import sqlite3

import pytest
import test_context_normalization
from test_channel_rules import Peer, Judge, raw_rules, row, event
from test_normalize import section
from test_label_adversarial import INVENTORY
from test_tail_titles import Titles
from rename_clock import Clock
from thread_status.closure import Enrollment
from thread_status.config import parse
from thread_status.engine import Consumer
from thread_status.integration import Runtime
from thread_status.jev import Decision
from thread_status.operations import parse_operations
from thread_status.store import Store

context_rig = test_context_normalization.rig
host_only = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='explicit frozen host required')


@host_only
@pytest.mark.asyncio
@pytest.mark.parametrize('case', INVENTORY, ids=['home-assistant', '闲聊'])
@pytest.mark.parametrize('owning', [False, True])
@pytest.mark.parametrize('scope', ['static', 'first_message'])
async def test_inventory_context_removal_uses_source_parent(context_rig, case, owning, scope):
    rig = context_rig
    rig.runtime.config = parse({'channels': [{'parents': ['789' if owning else '888'],
        'prefixes': [row('[长期跟踪]')]}]})
    if scope == 'first_message':
        rig.runtime.operations = replace(rig.runtime.operations, scopes={}, enroll_parents=frozenset({'789'}))
    title = case[3]
    e = rig.event(title)
    before = e.source.chat_name
    await rig.runtime.pre_gateway_dispatch(event=e)
    assert e.source.chat_name == (before.removesuffix(title) + title.removeprefix('[长期跟踪] ') if owning else before)
    assert not rig.runtime.diagnostics['context_normalize_error']


@pytest.mark.parametrize('case', INVENTORY, ids=['home-assistant', '闲聊'])
@pytest.mark.parametrize('form', ['chat', 'responses', 'anthropic'])
@pytest.mark.parametrize('owning', [False, True])
def test_inventory_metadata_removal_is_per_thread(tmp_path, case, form, owning):
    _, parent, thread, title = case
    raw = raw_rules()
    if owning:
        raw['channels'][0]['parents'] = [parent]
    ops = parse_operations({'enabled': True, 'normalize_metadata': True, 'enrollments': [
        {'thread_id': thread, 'parent_id': parent, 'guild_id': '99', 'task_id': thread, 'kind': 'task'}]})
    rt = Runtime(parse(raw), ops, tmp_path / 'data')
    rt.metadata_paths[thread] = 'Guild / #parent / '
    before = section('Guild / #parent / ' + title, thread)
    after = section('Guild / #parent / ' + title.removeprefix('[长期跟踪] '), thread) if owning else before
    request = ({'instructions': before} if form == 'responses' else
               {'system': [{'type': 'text', 'text': before}]} if form == 'anthropic' else
               {'messages': [{'role': 'system', 'content': before}]})
    request['input'] = '[长期跟踪] user literal'
    original = deepcopy(request)
    result = rt.middleware(request=request, platform='discord')
    output = result['request'] if result else request
    assert request == original and output['input'] == request['input']
    assert (output['instructions'] if form == 'responses' else output['system'][0]['text']
            if form == 'anthropic' else output['messages'][0]['content']) == after


@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True])
@pytest.mark.parametrize('deferred', [False, True])
@pytest.mark.parametrize('destination', ['B', 'default'])
async def test_real_set_move_ownership_does_not_transfer_to_other_thread(tmp_path, restart, deferred, destination):
    raw = raw_rules()
    raw['channels'][0]['prefixes'] = [row('[X]', direct=True)]
    cfg = parse(raw)
    scopes = {t: Enrollment(t, '99', '11', t, 'task', False) for t in ('101', '102')}
    store, peer, clock = Store(tmp_path / 'db'), Peer(scopes), Clock()
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0, clock=clock, sleep=clock.sleep)
    await engine.start()
    try:
        engine.submit(event(engine, '101', 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['101'].name == '[X] Business [42]'
        peer.views['102'] = replace(peer.views['102'], name='[X] Business [42]')
        if restart:
            await engine.aclose()
            store.close()
            store = Store(tmp_path / 'db')
            engine = Consumer(cfg, peer, None, store, scopes, coalesce=0, clock=clock, sleep=clock.sleep)
            await engine.start()
        raw['channels'][0]['parents'] = ['44']
        raw['channels'][0]['prefixes'] = []  # X disappears from all current sets.
        if destination == 'B':
            raw['channels'][1]['parents'] = ['11']
        engine.configure(parse(raw))
        for thread in scopes:
            if deferred:
                engine.rename_history[thread].extend([clock(), clock()])
            engine.submit(event(engine, thread, 'user_message', defer_semantic=True))
        await engine.drain()
        if deferred:
            assert set(engine.rename_pending) == set(scopes)
            await clock.advance(601)
            await engine.drain()
        status = '[B]' if destination == 'B' else '[默认]'
        assert peer.views['101'].name == status + ' Business [42]'
        assert peer.views['102'].name == status + ' [X] Business [42]'
    finally:
        await engine.aclose()
        store.close()


@host_only
@pytest.mark.asyncio
async def test_restart_ownership_hook_never_uses_sqlite(context_rig, tmp_path):
    rig = context_rig
    raw = raw_rules()
    raw['channels'][0]['parents'] = ['789']
    raw['channels'][0]['prefixes'] = [row('[X]', direct=True)]
    cfg = parse(raw)
    scopes = rig.runtime.scopes
    store, peer = Store(tmp_path / 'db'), Peer(scopes)
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine, '123', 'user_message', defer_semantic=True))
        await engine.drain()
    finally:
        await engine.aclose()
        store.close()
    store = Store(tmp_path / 'db')
    raw['channels'][0]['parents'] = ['888']
    rt = rig.runtime
    rt.data_dir.mkdir()
    rt.config = parse(raw)
    rt.store = store
    rt.consumer = Consumer(rt.config, peer, None, store, scopes, coalesce=0)
    rt.operations = replace(rt.operations, normalize_metadata=True)
    rt._save_report()  # Same ownership snapshot load as boot, before any hook.
    try:
        calls = []
        store.db.set_trace_callback(calls.append)
        for thread, expected in [('123', ' / Foo'), ('124', ' / [X] Foo')]:
            if thread == '124':
                # Same SDK source fixture; ownership from another thread grants nothing.
                rt.thread_owned_prefixes = {'124': rt.thread_owned_prefixes['123']}
            e = rig.event('[X] Foo')
            before = e.source.chat_name
            await rt.pre_gateway_dispatch(event=e)
            assert e.source.chat_name.endswith(expected)
            normalized = rt.middleware(request={'instructions': section(before)}, platform='discord')
            if thread == '123':
                assert normalized['request']['instructions'] == section(e.source.chat_name)
            else:
                assert normalized is None
        assert not calls and not rt.diagnostics['context_normalize_error']
    finally:
        store.close()


def test_ownership_bounds_and_fifo_eviction_survive_reload(tmp_path):
    path = tmp_path / 'db'
    store = Store(path)
    try:
        for n in range(17):
            store.own(f'[{n}]', thread='T')
        assert store.thread_owned['T'] == tuple(f'[{n}]' for n in range(1, 17))
        store.own('[1]', thread='T')  # Duplicate does not refresh first-verification age.
        store.own('[17]', thread='T')
        assert store.thread_owned['T'] == tuple(f'[{n}]' for n in range(2, 18))
        for n in range(1024):
            store.own('[same]', thread=str(n))
        assert len(store.thread_owned) == 1024 and 'T' not in store.thread_owned
        store.own('[new]', thread='0')  # Existing thread remains the oldest thread.
        store.own('[same]', thread='1024')
        assert '0' not in store.thread_owned and '1' in store.thread_owned
        snapshot = dict(store.thread_owned)
        rows = store.db.execute('SELECT thread,prefix FROM thread_owned ORDER BY rowid').fetchall()
        assert len(rows) == 1024
    finally:
        store.close()
    store = Store(path)
    try:
        assert store.thread_owned == snapshot
    finally:
        store.close()


@pytest.mark.asyncio
async def test_legacy_migration_only_default_and_never_new_global_rows(tmp_path):
    path = tmp_path / 'db'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE owned (prefix TEXT PRIMARY KEY)')
    db.execute('INSERT INTO owned VALUES (?)', ('[legacy]',))
    db.commit()
    db.close()
    store = Store(path)
    cfg = parse(raw_rules())
    scopes = {t: Enrollment(t, '99', p, t, 'task', False) for t, p in [('101', '11'), ('103', '33')]}
    peer = Peer(scopes)
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0)
    await engine.start()
    try:
        for t in scopes:
            peer.views[t] = replace(peer.views[t], name='[legacy] Foo')
            engine.submit(event(engine, t, 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['101'].name == '[执行中] [legacy] Foo'
        assert peer.views['103'].name == '[默认] Foo'
        assert '[执行中]' in store.owned()
    finally:
        await engine.aclose()
        store.close()
    store = Store(path)
    try:
        # New global rows must not become "legacy" on restart.
        assert store.legacy_owned == ('[legacy]',)
        engine = Consumer(cfg, peer, None, store, scopes)
        assert '[执行中]' not in engine.removal_prefixes('103')
        assert '[legacy]' not in engine.removal_prefixes('101')
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['equal', 'unverified', 'verified'])
async def test_thread_ownership_requires_actual_patch_and_get_readback(tmp_path, outcome):
    cfg = parse(raw_rules())
    scopes = {'101': Enrollment('101', '99', '11', '101', 'task', False)}
    peer, store = Peer(scopes), Store(tmp_path / 'db')
    if outcome == 'equal':
        peer.views['101'] = replace(peer.views['101'], name='[执行中] Business [42]')
    elif outcome == 'unverified':
        async def rejected(thread, name):
            peer.patches.append((thread, name))
        peer.rename = rejected
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine, '101', 'user_message', defer_semantic=True))
        await engine.drain()
        assert dict(store.thread_owned) == ({'101': ('[执行中]',)} if outcome == 'verified' else {})
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('channels', [False, True])
@pytest.mark.parametrize('proposal', ['[长期跟踪] Business [42] revised', 'Business [42] [长期跟踪] revised',
                                      '[retired] Business [42] revised', 'Business [42] [retired] revised'])
async def test_foreign_label_generation_rejected_even_inside_title(tmp_path, proposal, channels):
    raw = raw_rules()
    if not channels:
        raw.pop('channels')
    cfg = parse(raw)
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    peer, store, titles = Peer(scopes), Store(tmp_path / 'db'), Titles()
    store.own('[retired]', thread='other')
    # In no-channels mode the other set is absent, so seed recognition history.
    if not channels:
        store.own('[长期跟踪]', thread='other')
    titles.proposal = proposal
    class Rename(Judge):
        async def decide(self, config, candidates, state):
            assert state['title_projection_owned']
            return Decision('NO_CHANGE', False, False, True)
    engine = Consumer(cfg, peer, Rename(), store, scopes, titles=titles, coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine, '103'))
        await engine.drain()
        assert not titles.writes and not peer.patches
        assert engine.diagnostics['title_generation_failed'] == 1
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.parametrize('mode', ['absent', 'empty', 'mapped'])
def test_only_absent_channels_uses_new_global_ownership_for_removal(tmp_path, mode):
    raw = {'prefixes': [row('[默认]', direct=True)]}
    if mode != 'absent':
        raw['channels'] = [] if mode == 'empty' else [{'parents': ['11'], 'prefixes': []}]
    config = parse(raw)
    ops = parse_operations({'enabled': True, 'enrollments': [
        {'thread_id': '103', 'parent_id': '33', 'guild_id': '99', 'task_id': '103', 'kind': 'task'}]})
    store = Store(tmp_path / 'db')
    try:
        store.own('[X]', thread='other')
        consumer = Consumer(config, Peer(ops.scopes), None, store, ops.scopes)
        rt = Runtime(config, ops, tmp_path / 'data')
        rt.data_dir.mkdir()
        rt.store = store
        rt._save_report()
        expected = ('[默认]', '[X]') if mode == 'absent' else ('[默认]',)
        assert consumer.removal_prefixes('103') == rt.removal_prefixes('103') == expected
    finally:
        store.close()


@pytest.mark.parametrize('form', ['chat', 'responses', 'anthropic'])
def test_no_channels_metadata_matches_literal_global_sequence(tmp_path, form):
    from thread_status.normalize import normalize_request
    cfg = parse({'prefixes': [row('[默认]')]})
    rt = Runtime(cfg, parse_operations({'enabled': True, 'normalize_metadata': True,
        'enrollments': [{'thread_id': '103', 'parent_id': '33', 'guild_id': '99',
                         'task_id': '103', 'kind': 'task'}]}), tmp_path / 'data')
    rt.owned_prefixes = ('[historic]', '[默认]')
    rt.thread_owned_prefixes = {'elsewhere': ('[ignored]',)}
    path = 'Guild / #parent / '
    rt.metadata_paths['103'] = path
    before = section(path + '[historic] [默认] [business] Foo', '103')
    request = ({'instructions': before} if form == 'responses' else
               {'system': [{'type': 'text', 'text': before}]} if form == 'anthropic' else
               {'messages': [{'role': 'system', 'content': before}]})
    request['prompt_cache_key'] = 'untouched'
    expected, code = normalize_request(request, cfg.displays + rt.owned_prefixes, {'103': path})
    assert rt.removal_prefixes('103') == cfg.displays + rt.owned_prefixes
    result = rt.middleware(request=request, platform='discord')
    assert result == {'request': expected, 'source': 'discord-thread-status', 'reason': code}


def test_eviction_never_falls_back_to_new_global_history(tmp_path):
    store = Store(tmp_path / 'db')
    cfg = parse(raw_rules())
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    try:
        for n in range(17):
            store.own(f'[old{n}]', thread='103')
        consumer = Consumer(cfg, Peer(scopes), None, store, scopes)
        assert '[old0]' in store.owned() and '[old0]' not in consumer.removal_prefixes('103')
        assert '[old1]' in consumer.removal_prefixes('103')
        frozen = store.thread_owned
        store.own('[next]', thread='103')
        assert '[old1]' in frozen['103'] and '[old1]' not in store.thread_owned['103']
        with pytest.raises(TypeError):
            store.thread_owned['103'] = ()
    finally:
        store.close()


def test_global_and_thread_ownership_commit_atomically(tmp_path):
    store = Store(tmp_path / 'db')
    try:
        snapshot = store.thread_owned
        store.db.execute("CREATE TRIGGER reject_thread BEFORE INSERT ON thread_owned "
                         "BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
        with pytest.raises(sqlite3.IntegrityError):
            store.own('[X]', thread='103')
        assert not store.owned() and store.thread_owned is snapshot
        assert store.db.execute('SELECT COUNT(*) FROM thread_owned').fetchone()[0] == 0
    finally:
        store.close()


@host_only
@pytest.mark.asyncio
@pytest.mark.parametrize('parent_mode', ['fallback', 'inherited', 'override'])
async def test_legacy_context_concession_is_fallback_only(context_rig, parent_mode):
    rig = context_rig
    raw = {'prefixes': [row('[默认]')], 'channels': [{'parents': ['888']}]}
    if parent_mode != 'fallback':
        raw['channels'][0]['parents'] = ['789']
    if parent_mode == 'override':
        raw['channels'][0]['prefixes'] = [row('[A]')]
    rig.runtime.config = parse(raw)
    rig.runtime.legacy_owned_prefixes = ('[legacy]',)
    e = rig.event('[legacy] Foo')
    before = e.source.chat_name
    await rig.runtime.pre_gateway_dispatch(event=e)
    assert e.source.chat_name == (before.replace('[legacy] Foo', 'Foo') if parent_mode == 'fallback' else before)
    assert not rig.runtime.diagnostics['context_normalize_error']


@pytest.mark.asyncio
@pytest.mark.parametrize('case', INVENTORY, ids=['home-assistant', '闲聊'])
async def test_inventory_owning_set_replaces_in_real_consumer(tmp_path, case):
    _, parent, thread, title = case
    raw = raw_rules()
    raw['channels'][0]['parents'] = [parent]
    scopes = {thread: Enrollment(thread, '99', parent, thread, 'task', False)}
    store, peer = Store(tmp_path / 'db'), Peer(scopes)
    peer.views[thread] = replace(peer.views[thread], name=title)
    consumer = Consumer(parse(raw), peer, None, store, scopes, coalesce=0)
    await consumer.start()
    try:
        consumer.submit(event(consumer, thread, 'user_message', defer_semantic=True))
        await consumer.drain()
        assert peer.views[thread].name == '[执行中] ' + title.removeprefix('[长期跟踪] ')
    finally:
        await consumer.aclose()
        store.close()


def test_retained_status_recognition_keeps_global_longest_match_guard(tmp_path):
    cfg = parse({'prefixes': [row('[X]')], 'channels': [
        {'parents': ['11'], 'prefixes': [row('[X]foreign')]}]})
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    store = Store(tmp_path / 'db')
    try:
        consumer = Consumer(cfg, Peer(scopes), None, store, scopes)
        assert '[X]foreign' not in consumer.removal_prefixes('103')
        # Recognition stays global, even when a removable own-set label is a
        # strict prefix of another set's display. Never misidentify/reapply it.
        assert consumer.retained_display('[X]foreign Topic', cfg) == ''
        assert consumer.retained_display('[X] Topic', cfg) == '[X]'
    finally:
        store.close()
