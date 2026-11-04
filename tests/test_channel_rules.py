"""Per-parent policies through real Consumer; synthetic I/O only."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest

from thread_status.closure import Closure, Enrollment, Receipt, ThreadView, WorkFacts
from thread_status.config import ConfigError, load, parse
from thread_status.engine import Consumer, Event
from thread_status.integration import Runtime
from thread_status.jev import Decision, payload
from thread_status.operations import parse_operations
from thread_status.store import Store
from test_tail_titles import Titles

ROOT = Path(__file__).resolve().parents[1]


def row(display, *, direct=False, close=False, command=None):
    return {'display': display, 'description': display + ' description',
            'triggers': {'user_message': 'direct' if direct else 'off',
                         'assistant_message': 'jev', 'tool_message': 'jev',
                         'command_list': [command] if command else []},
            'auto_close': close, 'auto_close_delay_seconds': 180 if close else 0}


def raw_rules():
    return {'auto_title': True,
            'triggers': {'user_message': True, 'tool_message': True, 'assistant_message': True},
            'prefixes': [row('[默认]', direct=True), row('[已暂停]', command='/stop')],
            'channels': [
                {'name': 'A', 'parents': ['11'], 'auto_title': False,
                 'prefixes': [row('[执行中]', direct=True), row('[长期跟踪]', close=True)]},
                {'name': 'B', 'parents': ['22', '23'], 'auto_title': False,
                 'prefixes': [row('[B]', direct=True, close=True, command='/custom')]}]}


def test_inheritance_replacement_and_revisions():
    raw = raw_rules()
    raw['channels'] += [{'parents': ['44'], 'triggers': {'assistant_message': True}},
                        {'parents': ['55'], 'prefixes': []}]
    cfg = parse(raw)
    default = parse({k: v for k, v in raw.items() if k != 'channels'})
    assert cfg.revision == default.revision
    assert cfg.for_parent('unknown') is cfg
    a = cfg.for_parent('11')
    assert not a.auto_title and dict(a.enabled) == dict(default.enabled)
    assert [p.display for p in a.prefixes] == ['[执行中]', '[长期跟踪]']
    assert cfg.for_parent('22') is cfg.for_parent('23')
    assert cfg.for_parent('44').prefixes == default.prefixes
    assert dict(cfg.for_parent('44').enabled) == {
        'user_message': False, 'tool_message': False, 'assistant_message': True}
    assert cfg.for_parent('55').prefixes == ()
    revised = deepcopy(raw)
    revised['channels'][0]['prefixes'][0]['description'] += ' changed'
    other = parse(revised)
    assert a.revision != other.for_parent('11').revision
    assert cfg.for_parent('22').revision == other.for_parent('22').revision
    assert cfg.revision == other.revision
    revised['channels'][0]['name'] = 'diagnostic only'
    revised['channels'][0]['parents'] += ['12']
    renamed = parse(revised)
    assert other.for_parent('11') == renamed.for_parent('12')
    assert parse({'channels': [{'parents': ['1']}]}).for_parent('1') == parse({})


@pytest.mark.parametrize('channels', [None, {}, 'bad', [None], [{}], [{'parents': []}],
    [{'parents': '11'}], [{'parents': [11]}], [{'parents': [True]}],
    [{'parents': ['0']}], [{'parents': ['01']}], [{'parents': ['１２']}],
    [{'parents': ['1' * 21]}], [{'parents': ['11', '11']}],
    [{'parents': ['11']}, {'parents': ['11']}],
    [{'parents': ['11'], 'unknown': False}], [{'parents': ['11'], 'channels': []}],
    [{'parents': ['11'], 'name': ''}], [{'parents': ['11'], 'name': 1}],
    [{'parents': ['11'], 'auto_title': 1}],
    [{'parents': ['11'], 'triggers': {'unknown': True}}],
    [{'parents': ['11'], 'triggers': {'user_message': 1}}],
    [{'parents': ['11'], 'prefixes': [row('[x]'), row('[x]')]}],
    [{'parents': ['11'], 'prefixes': [dict(row('[x]'), extra=1)]}],
    [{'parents': ['11'], 'prefixes': [dict(row('[x]'), auto_close=True,
                                          auto_close_delay_seconds=True)]}],
    [{'parents': [str(i + 1)]} for i in range(65)],
    [{'parents': [str(i + 1) for i in range(201)]}],
    [{'parents': [str(i + 1) for i in range(101)]},
     {'parents': [str(i + 102) for i in range(100)]}],
    [{'parents': ['11'], 'prefixes': [row(f'[{i}]') for i in range(201)]}],
])
def test_reject_channels(channels):
    with pytest.raises(ConfigError):
        parse({'channels': channels})


def test_limits_and_nested_unique_yaml(tmp_path):
    assert len(parse({'channels': [{'parents': [str(i + 1)]} for i in range(64)]}).channels) == 64
    assert len(parse({'channels': [{'parents': [str(i + 1) for i in range(200)]}]}).channels[0].parents) == 200
    path = tmp_path / 'vocabulary.yaml'
    for body in ('channels:\n- parents: ["11"]\n  auto_title: true\n  auto_title: false\n',
                 'channels:\n- parents: ["11"]\n  triggers: {user_message: true, user_message: false}\n'):
        path.write_text(body)
        with pytest.raises(ConfigError):
            load(path)


class Peer:
    def __init__(self, scopes):
        self.views = {t: ThreadView(t, s.guild, s.parent, 'Business [42]', 11, False, False, True, 0)
                      for t, s in scopes.items()}
        self.patches = []

    async def get_thread(self, thread):
        return self.views[thread]

    async def rename(self, thread, name):
        self.patches.append((thread, name))
        self.views[thread] = replace(self.views[thread], name=name)

    async def page(self, thread, after):
        return []

    async def archive(self, thread, archived):
        self.views[thread] = replace(self.views[thread], archived=archived)


class Judge:
    def __init__(self):
        self.calls = []
        self.release = asyncio.Event()
        self.release.set()

    async def decide(self, config, candidates, state):
        self.calls.append((config, candidates, state, payload(config, candidates, state)))
        await self.release.wait()
        return Decision('s0' if candidates else 'NO_CHANGE', True, True)

    async def aclose(self):
        pass


@pytest.fixture
def rig(tmp_path):
    cfg = parse(raw_rules())
    scopes = {t: Enrollment(t, '99', p, t, 'task', False)
              for t, p in [('101', '11'), ('102', '22'), ('103', '33')]}
    peer, judge = Peer(scopes), Judge()
    store = Store(tmp_path / 'state.db')
    closure = Closure(store, peer, scopes, cfg,
                      lambda s: WorkFacts(s.task, 'ledger', 0, 0, 0, False, '999'),
                      enabled=True, exclusive_writer=True, clock=lambda: 101.)
    engine = Consumer(cfg, peer, judge, store, scopes, closure=closure,
                      titles=Titles(), coalesce=0)
    yield engine, peer, judge, closure, store
    store.close()


def event(engine, thread, kind='assistant_message', **kw):
    return Event(thread, kind, f'{kind}:{engine.generations[thread]}', engine.generations[thread],
                 'synthetic evidence', session_id='sid', **kw)


@pytest.mark.asyncio
async def test_real_consumer_routes_and_rename_question(rig):
    engine, peer, judge, _, _ = rig
    await engine.start()
    try:
        for thread in engine.scopes:
            engine.submit(event(engine, thread, 'user_message', defer_semantic=True))
        await engine.drain()
        assert {t: v.name for t, v in peer.views.items()} == {
            '101': '[执行中] Business [42]', '102': '[B] Business [42]', '103': '[默认] Business [42]'}
        for thread in engine.scopes:
            engine.submit(event(engine, thread))
        await engine.drain()
        calls = {state['task_scope']: (c, candidates, request) for c, candidates, state, request in judge.calls}
        assert set(calls) == set(engine.scopes)
        for thread, displays in [('101', ['[执行中]', '[长期跟踪]']), ('102', ['[B]']),
                                 ('103', ['[默认]', '[已暂停]'])]:
            cfg, candidates, request = calls[thread]
            assert [p.display for p in candidates] == displays
            assert cfg.revision == engine.config.for_parent(engine.scopes[thread].parent).revision
            assert ('rename' in request['questions']) == (thread == '103')
        engine.stop('101', '/stop')
        engine.stop('102', '/custom')
        engine.stop('103', '/stop')
        await engine.drain()
        assert peer.views['101'].name == '[执行中] Business [42]'
        assert peer.views['102'].name == '[B] Business [42]'
        assert peer.views['103'].name == '[已暂停] Business [42]'
    finally:
        await engine.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('with_channels', [False, True])
async def test_effective_set_stripping_and_unowned_default(tmp_path, with_channels):
    raw = raw_rules()
    if not with_channels:
        raw.pop('channels')
    cfg = parse(raw)
    scopes = {'101': Enrollment('101', '99', '11', '101', 'task', False),
              '103': Enrollment('103', '99', '33', '103', 'task', False)}
    peer = Peer(scopes)
    for t in scopes:
        peer.views[t] = replace(peer.views[t], name='[长期跟踪] [unknown] Foo')
    store = Store(tmp_path / 'state.db')
    engine = Consumer(cfg, peer, None, store, scopes, coalesce=0)
    await engine.start()
    try:
        for t in scopes:
            engine.submit(event(engine, t, 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['101'].name == ('[执行中] [unknown] Foo' if with_channels
                                           else '[默认] [长期跟踪] [unknown] Foo')
        assert peer.views['103'].name == '[默认] [长期跟踪] [unknown] Foo'
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
async def test_config_edit_isolates_pending_and_closure(rig):
    engine, peer, _, closure, store = rig
    try:
        for thread in ('101', '102'):
            cfg = engine.config.for_parent(engine.scopes[thread].parent)
            closure.set_generation(thread, 0)
            assert await closure.consider(cfg.prefixes[-1], Decision('s0', True, True),
                                          Receipt(thread, thread, 'pub', '10', 100., 0, 'final'))
            engine.submit(event(engine, thread, 'tool_message'))
            # New evidence invalidates closure; create the post-evidence candidate again.
            assert await closure.consider(cfg.prefixes[-1], Decision('s0', True, True),
                                          Receipt(thread, thread, 'pub', '10', 100., 0, 'final'))
        old_b = store.candidates()['102']
        old_b_slots = engine.pending['102']
        old_a = engine.pending['101']['tool_message']
        changed = raw_rules()
        changed['channels'][0]['prefixes'][-1]['description'] += ' edited'
        engine.configure(parse(changed))
        assert engine.generations['101'] == 1 and engine.generations['102'] == 0
        assert '101' not in engine.pending and engine.pending['102'] is old_b_slots
        assert not engine._valid(*old_a)
        assert '101' not in store.candidates() and store.candidates()['102'] == old_b
        assert closure._current('102', old_b)
        assert old_b['config'] == engine.config.for_parent('22').revision
        closure.clock = lambda: 500.
        await closure.tick()
        assert peer.views['102'].archived and not peer.views['101'].archived
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_runtime_stop_and_summary_use_effective_set(rig, tmp_path):
    engine, peer, _, _, store = rig
    rt = Runtime(engine.config, parse_operations({'enabled': True}), tmp_path / 'data')
    rt.data_dir.mkdir()
    rt.consumer, rt.store = engine, store
    rt.sessions.update(a='101', b='102', default='103')
    await engine.start()
    try:
        for key in ('a', 'b', 'default'):
            rt._stopped(key, 'stop_command')
        await engine.drain()
        assert peer.patches == [('103', '[已暂停] Business [42]')]
        expected = [{'name': 'default', 'parent_count': 0, 'revision': engine.config.revision[:12], 'prefix_count': 2},
                    {'name': 'A', 'parent_count': 1, 'revision': engine.config.for_parent('11').revision[:12], 'prefix_count': 2},
                    {'name': 'B', 'parent_count': 2, 'revision': engine.config.for_parent('22').revision[:12], 'prefix_count': 1}]
        assert rt.report()['rule_sets'] == expected
        assert json.loads((rt.data_dir / 'status.json').read_text())['rule_sets'] == expected
    finally:
        rt.store = None
        await rt.aclose()


def test_absent_channels_matches_base_config_and_payload(tmp_path):
    # Execute the literal BASE parser (not a rewritten expectation). A vendored copy keeps this
    # runnable from an exported source tree without .git; its git blob id pins it to v0.2.1
    # e329c8adaaa1e76d8d33d63a26548f971a4e3762:thread_status/config.py.
    raw = (ROOT / 'tests/fixtures/base_v021_config.py.txt').read_bytes()
    assert hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest() == '1140f0c2c5e04cca34dedcf9e340e046d8aac34d'
    source = raw.decode('utf-8')
    namespace = {'__name__': 'channel_rules_base_config'}
    exec(compile(source, '<BASE config>', 'exec'), namespace)
    baseline = namespace['load'](ROOT / 'examples/discord.yaml')
    current = load(ROOT / 'examples/discord.yaml')
    for field in ('enabled', 'auto_title', 'revision', 'prompt'):
        assert getattr(current, field) == getattr(baseline, field)
    assert [vars(p) for p in current.prefixes] == [vars(p) for p in baseline.prefixes]
    state = {'title_requested': True, 'base_title': 'Business'}
    assert payload(current, current.prefixes, state) == payload(baseline, baseline.prefixes, state)
    assert hashlib.sha256(current.prompt.encode()).digest() == hashlib.sha256(baseline.prompt.encode()).digest()


def test_addendum_deterministic_includes_effective_lines():
    raw = raw_rules()
    cfg = parse(raw)
    raw['channels'].reverse()
    raw['channels'][0]['parents'].reverse()
    assert cfg.discord_prompt == parse(raw).discord_prompt
    assert cfg.discord_prompt.startswith(cfg.prompt + '\n')
    assert 'A' in cfg.discord_prompt and '11' in cfg.discord_prompt
    assert '[长期跟踪]: [长期跟踪] description' in cfg.discord_prompt
    assert len(cfg.discord_prompt) <= 4000
    assert cfg.prompt == parse({k: v for k, v in raw.items() if k != 'channels'}).prompt
    raw['channels'][0]['auto_title'] = True
    assert cfg.discord_prompt != parse(raw).discord_prompt


@pytest.mark.parametrize('form', ['chat', 'responses', 'anthropic'])
def test_metadata_middleware_preserves_foreign_labels_without_rewriting_text(tmp_path, form):
    from test_normalize import section
    rt = Runtime(parse(raw_rules()), parse_operations({'enabled': True, 'normalize_metadata': True,
        'enrollments': [{'thread_id': '103', 'guild_id': '99', 'parent_id': '33',
                         'task_id': '103', 'kind': 'task'}]}), tmp_path / 'data')
    rt.metadata_paths['103'] = 'Guild / #parent / '
    before = section('Guild / #parent / [长期跟踪] [unknown] Foo', '103')
    request = {'instructions': before} if form == 'responses' else (
        {'system': [{'type': 'text', 'text': before}]} if form == 'anthropic' else
        {'messages': [{'role': 'system', 'content': before}]})
    request['input'] = '[长期跟踪] user literal'
    assert rt.middleware(request=request, platform='discord') is None
    assert request['input'] == '[长期跟踪] user literal'
    assert (request['instructions'] if form == 'responses' else request['system'][0]['text']
            if form == 'anthropic' else request['messages'][0]['content']) == before


@pytest.mark.asyncio
async def test_inflight_a_edit_does_not_cancel_b_or_promote_a(rig):
    engine, peer, judge, _, _ = rig
    judge.release.clear()
    await engine.start()
    try:
        for thread in ('101', '102'):
            engine.submit(event(engine, thread))
        async with asyncio.timeout(5):
            while len(judge.calls) < 2:
                await asyncio.sleep(0)
        changed = raw_rules()
        changed['channels'][0]['prefixes'][0]['display'] = '[新A]'
        engine.configure(parse(changed))
        judge.release.set()
        await engine.drain()
        assert peer.patches == [('102', '[B] Business [42]')]
        assert engine.diagnostics['stale_decision'] == 1
    finally:
        judge.release.set()
        await engine.aclose()


@pytest.mark.asyncio
async def test_default_edit_preserves_fully_overridden_sets_and_mapping_move(rig):
    engine, peer, _, _, _ = rig
    try:
        before = {t: engine.thread_config(t).revision for t in engine.scopes}
        changed = raw_rules()
        changed['prefixes'][0]['description'] += ' default edit'
        engine.configure(parse(changed))
        assert engine.generations == {'101': 0, '102': 0, '103': 1}
        assert engine.thread_config('101').revision == before['101']
        changed['channels'][0]['parents'] = ['22']
        changed['channels'][1]['parents'] = ['11', '23']
        engine.configure(parse(changed))
        assert engine.generations == {'101': 1, '102': 1, '103': 1}
        await engine.start()
        engine.submit(event(engine, '101', 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['101'].name == '[B] Business [42]'
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_dynamic_scope_selects_channel_rule(rig):
    engine, peer, _, closure, _ = rig
    scope = Enrollment('104', '99', '23', '104', 'task', True)
    assert engine.enroll(scope)
    peer.views['104'] = ThreadView('104', '99', '23', 'Foo', 11, False, False, True, 0)
    await engine.start()
    try:
        engine.submit(event(engine, '104', 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['104'].name == '[B] Foo'
        assert closure.thread_config('104') == engine.thread_config('104')
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_reload_runtime_and_thread_store_history(rig, tmp_path):
    engine, peer, _, _, store = rig
    rt = Runtime(engine.config, parse_operations({'enabled': True}), tmp_path / 'data')
    rt.consumer = engine
    store.own('[historic]', thread='101')
    peer.views['101'] = replace(peer.views['101'], name='[historic] [长期跟踪] Foo')
    changed = raw_rules()
    changed['channels'][0]['prefixes'] = [row('[新A]', direct=True)]
    # Seed verified history for this exact thread, not global history from a peer.
    store.own('[长期跟踪]', thread='101')
    rt.reconfigure(parse(changed))
    assert rt.config is engine.config
    assert rt.report()['rule_sets'][1]['revision'] == engine.thread_config('101').revision[:12]
    await engine.start()
    try:
        engine.submit(event(engine, '101', 'user_message', defer_semantic=True))
        await engine.drain()
        assert peer.views['101'].name == '[新A] Foo'
    finally:
        await rt.aclose()


def test_example_budget_and_unmanaged_entry_policies():
    cfg = load(ROOT / 'examples/channel-rules.yaml')
    assert len(cfg.discord_prompt) <= 4000
    assert len(cfg.channels) == 5
    assert sum(len(r.parents) for r in cfg.channels) == 7
    for group in cfg.channels:
        assert not group.config.auto_title
    for parent in ('100000000000000006', '100000000000000007'):
        effective = cfg.for_parent(parent)
        for kind in ('user_message', 'tool_message', 'assistant_message', 'command'):
            route = effective.route(kind, '/stop')
            assert not route.direct and not route.candidates


@pytest.mark.asyncio
async def test_foreign_prefix_cannot_authorize_closure(rig):
    engine, _, _, closure, _ = rig
    try:
        closure.set_generation('101', 0)
        foreign = engine.config.for_parent('22').prefixes[0]
        assert not await closure.consider(foreign, Decision('s0', True, True),
            Receipt('101', '101', 'pub', '10', 100., 0, 'final'))
    finally:
        await engine.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('owned', [False, True])
async def test_business_only_rename_does_not_reapply_foreign_status(rig, owned):
    engine, peer, _, _, store = rig
    raw = raw_rules()
    for p in raw['prefixes']:
        p['triggers']['assistant_message'] = 'off'
    engine.configure(parse(raw))
    peer.views['103'] = replace(peer.views['103'], name='[长期跟踪] Business [42]')
    if owned:
        store.own('[长期跟踪]', thread='103')

    class RenameOnly(Judge):
        async def decide(self, config, candidates, state):
            assert not candidates
            assert state['base_title'] == ('Business [42]' if owned else '[长期跟踪] Business [42]')
            assert state['title_projection_owned'] is owned
            return Decision('NO_CHANGE', False, False, True)

    engine.jev = RenameOnly()
    await engine.start()
    try:
        engine.submit(event(engine, '103'))
        await engine.drain()
        assert peer.views['103'].name == ('Business [42] new topic' if owned else '[长期跟踪] Business [42]')
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_verified_publisher_promotions_use_thread_revision(rig):
    from thread_status.publisher import Publisher
    engine, peer, judge, _, store = rig
    raw = raw_rules()
    raw['channels'][0]['prefixes'].reverse()  # First candidate now closeable in both groups.
    engine.configure(parse(raw))

    async def get_message(thread, message):
        return {'id': message, 'author_id': 'bot', 'bot': True,
                'content': 'synthetic final', 'delivered_at': 100.}

    peer.get_message = get_message
    publisher = Publisher(engine, peer, 'synthetic', 'bot')
    try:
        for thread in ('101', '102'):
            args = dict(thread=thread, task=thread, message='10', generation=engine.generations[thread],
                        body='synthetic final')
            assert await publisher.delivered(**args, phase='stage')
            assert await publisher.delivered(**args, phase='final')
        assert len(engine.promotions) == 2
        raw['channels'][0]['prefixes'][0]['description'] += ' changed'
        engine.configure(parse(raw))
        await engine.start()
        await engine.drain()
        assert not engine.promotions
        assert len(judge.calls) == 1 and judge.calls[0][2]['task_scope'] == '102'
        assert peer.patches == [('102', '[B] Business [42]')]
        assert set(store.candidates()) == {'102'}
        assert store.candidates()['102']['config'] == engine.thread_config('102').revision
    finally:
        await engine.aclose()
