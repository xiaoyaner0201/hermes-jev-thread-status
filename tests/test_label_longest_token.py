"""Longest-token authority regressions, including stacked and deferred paths."""
from dataclasses import replace
import os

import pytest
import test_context_normalization
from rename_clock import Clock
from test_channel_rules import Peer, Judge, row, event
from test_normalize import section
from test_tail_titles import Titles
from thread_status.closure import Enrollment
from thread_status.config import parse
from thread_status.engine import Consumer
from thread_status.integration import Runtime
from thread_status.jev import Decision
from thread_status.operations import parse_operations
from thread_status.prefix_policy import removal_recognition
from thread_status.store import Store
from thread_status.titles import strip_authorized, strip_prefixes, validate_generated

context_rig = test_context_normalization.rig
host_only = pytest.mark.skipif(not os.getenv('HERMES_SOURCE'), reason='pinned host required')


@pytest.mark.parametrize('title,authorized,expected', [
    ('[X]foreign Business [42]', ('[X]',), '[X]foreign Business [42]'),
    ('[X] Business [42]', ('[X]',), 'Business [42]'),
    ('[X]\t[X]foreign Business [42]', ('[X]',), '[X]foreign Business [42]'),
    ('[X][X]foreign[X] Business [42]', ('[X]',), '[X]foreign[X] Business [42]'),
    ('[X]foreign [X] Business [42]', ('[X]', '[X]foreign'), 'Business [42]'),
    ('[X]foreign [X] Business [42]', ('[X]foreign',), '[X] Business [42]'),
    ('[a+] [X]foreign Business [42]', ('[a+]', '[X]'), '[X]foreign Business [42]'),
    ('Business [42] [X]', ('[X]',), 'Business [42] [X]'),
])
def test_longest_token_is_authorized_again_after_each_removal(title, authorized, expected):
    recognized = ('[X]', '[X]foreign', '[a+]')
    assert strip_authorized(title, recognized, authorized) == expected
    assert strip_prefixes(title, authorized, recognized=recognized) == expected


@pytest.mark.parametrize('mode', ['absent', 'empty', 'mapped'])
def test_recognition_includes_all_history_without_changing_legacy_strip(mode):
    raw = {'prefixes': [row('[X]')]}
    if mode != 'absent':
        raw['channels'] = [] if mode == 'empty' else [{'parents': ['888']}]
    recognized = removal_recognition(parse(raw), ('[global]',),
                                     {'other': ('[X]foreign',)}, ('[legacy]',))
    if mode == 'absent':
        assert recognized is None
        assert strip_prefixes('[X]foreign Business [42]', ('[X]',), recognized=recognized) == 'foreign Business [42]'
    else:
        assert set(recognized) == {'[X]', '[global]', '[X]foreign', '[legacy]'}
        assert strip_prefixes('[X]foreign Business [42]', ('[X]',), recognized=recognized) == '[X]foreign Business [42]'


def rules(history=False):
    return {'auto_title': True, 'triggers': {'user_message': True, 'assistant_message': True},
            'prefixes': [row('[X]'), row('[run]', direct=True)],
            'channels': [] if history else [{'parents': ['888'], 'prefixes': [row('[X]foreign')]}]}


@pytest.mark.asyncio
@pytest.mark.parametrize('history', [False, True])
@pytest.mark.parametrize('deferred', [False, True])
@pytest.mark.parametrize('title,expected', [
    ('[X] Business [42]', '[run] Business [42]'),
    ('[X]foreign Business [42]', '[run] [X]foreign Business [42]'),
    ('[X]\t[X]foreign Business [42]', '[run] [X]foreign Business [42]'),
])
async def test_consumer_and_fresh_deferred_render_respect_longest_token(tmp_path, history, deferred, title, expected):
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    store, peer, clock = Store(tmp_path / 'db'), Peer(scopes), Clock()
    if history:
        store.own('[X]foreign', thread='other')
    engine = Consumer(parse(rules(history)), peer, None, store, scopes, coalesce=0,
                      clock=clock, sleep=clock.sleep)
    await engine.start()
    try:
        if deferred:
            engine.rename_history['103'].extend([clock(), clock()])
        else:
            peer.views['103'] = replace(peer.views['103'], name=title)
        engine.submit(event(engine, '103', 'user_message', defer_semantic=True))
        await engine.drain()
        if deferred:
            assert '103' in engine.rename_pending and not peer.patches
            # The pending projection must re-render this fresh GET, not its old title.
            peer.views['103'] = replace(peer.views['103'], name=title)
            await clock.advance(601)
            await engine.drain()
        assert peer.views['103'].name == expected
        assert peer.patches == [('103', expected)]
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('owning', [False, True])
async def test_longer_history_authority_is_same_thread_only(tmp_path, owning):
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    store, peer = Store(tmp_path / 'db'), Peer(scopes)
    store.own('[X]foreign', thread='103' if owning else 'other')
    peer.views['103'] = replace(peer.views['103'], name='[X]foreign [X] Business [42]')
    engine = Consumer(parse(rules(True)), peer, None, store, scopes, coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine, '103', 'user_message', defer_semantic=True))
        await engine.drain()
        expected = '[run] Business [42]' if owning else '[run] [X]foreign [X] Business [42]'
        assert peer.views['103'].name == expected
    finally:
        await engine.aclose()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('native', ['foreign Business [42]', '[X]foreign Business [42]'])
async def test_tail_baseline_cannot_bootstrap_from_partially_deleted_foreign_label(tmp_path, native):
    scopes = {'103': Enrollment('103', '99', '33', '103', 'task', False)}
    store, peer, titles = Store(tmp_path / 'db'), Peer(scopes), Titles()
    peer.views['103'] = replace(peer.views['103'], name='[X] [X]foreign Business [42]')
    titles.title = native
    states = []
    class Rename(Judge):
        async def decide(self, config, candidates, state):
            states.append(state)
            return Decision('NO_CHANGE', False, False, True)
    engine = Consumer(parse(rules()), peer, Rename(), store, scopes, titles=titles, coalesce=0)
    await engine.start()
    try:
        engine.submit(event(engine, '103'))
        await engine.drain()
        assert len(states) == 1
        assert states[0]['base_title'] == '[X]foreign Business [42]'
        assert states[0]['title_projection_owned'] is (native == '[X]foreign Business [42]')
        if native.startswith('[X]'):
            assert titles.writes == [('sid', titles.proposal)]
            assert peer.patches == [('103', '[X] ' + titles.proposal)]
        else:
            assert not titles.calls and not titles.writes and not peer.patches
    finally:
        await engine.aclose()
        store.close()


@host_only
@pytest.mark.asyncio
@pytest.mark.parametrize('history', [False, True])
async def test_context_removes_authorized_stack_then_stops_at_longer_foreign_token(context_rig, history):
    rt = context_rig.runtime
    rt.config = parse(rules(history))
    if history:
        rt.thread_owned_prefixes = {'other': ('[X]foreign',)}
    e = context_rig.event('[X] [X]foreign Business [42]')
    before = e.source.chat_name
    await rt.pre_gateway_dispatch(event=e)
    assert e.source.chat_name == before.replace('[X] [X]foreign', '[X]foreign')
    assert not rt.diagnostics['context_normalize_error']


@pytest.mark.parametrize('form', ['chat', 'responses', 'anthropic'])
@pytest.mark.parametrize('history', [False, True])
def test_metadata_removes_authorized_stack_then_stops_at_longer_foreign_token(tmp_path, form, history):
    rt = Runtime(parse(rules(history)), parse_operations({'enabled': True, 'normalize_metadata': True,
        'enrollments': [{'thread_id': '103', 'parent_id': '33', 'guild_id': '99',
                         'task_id': '103', 'kind': 'task'}]}), tmp_path / 'data')
    if history:
        rt.legacy_owned_prefixes = ('[X]foreign',)
        # Explicitly mapped inheritance gets no fallback legacy deletion concession.
        rt.config = parse(dict(rules(True), channels=[{'parents': ['33']}]))
    rt.metadata_paths['103'] = 'Guild / #parent / '
    before = section('Guild / #parent / [X] [X]foreign Business [42]', '103')
    request = ({'instructions': before} if form == 'responses' else
               {'system': [{'type': 'text', 'text': before}]} if form == 'anthropic' else
               {'messages': [{'role': 'system', 'content': before}]})
    result = rt.middleware(request=request, platform='discord')['request']
    after = (result['instructions'] if form == 'responses' else result['system'][0]['text']
             if form == 'anthropic' else result['messages'][0]['content'])
    assert after == before.replace('[X] [X]foreign', '[X]foreign')


@pytest.mark.parametrize('label', ['[X]', '[a+]', '[retired]'])
@pytest.mark.parametrize('position', ['leading', 'interior', 'suffix'])
def test_generated_containment_is_literal_and_keeps_identifier_check(label, position):
    title = {'leading': label + ' Business [42]', 'interior': 'Business ' + label + ' [42]',
             'suffix': 'Business [42]' + label}[position]
    with pytest.raises(ValueError, match='^invalid_generated_title$'):
        validate_generated(title, ('Business [42]',), (label,))
    assert validate_generated('Business [42] revised', ('Business [42]',), (label,)) == 'Business [42] revised'
    with pytest.raises(ValueError, match='^identifier_lost$'):
        validate_generated('Business revised', ('Business [42]',), (label,))
