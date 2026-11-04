"""Persistent business provenance is independent of prefix ownership."""
from dataclasses import replace

import pytest

from thread_status.engine import Consumer, Event
from thread_status.store import Store
from test_tail_titles import Judge, Titles, event, vocabulary
from rename_clock import Clock


@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True])
@pytest.mark.parametrize('prefix_only_first', [False, True])
async def test_between_assessment_human_name_survives(setup, tmp_path, restart, prefix_only_first):
    store, peer, scope = setup
    titles, judge = Titles(), Judge()
    clock = Clock()
    e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles, coalesce=0,
                 clock=clock, sleep=clock.sleep)
    await e.start()
    reopened = None
    try:
        gen = e.new_work('123')
        # Prefix ownership alone is not initial business provenance.
        e.submit(Event('123', 'user_message', 'u1', gen, 'task'))
        await e.drain()
        assert peer.view.name == '[run] Business [42]'
        assert store.business_matches('123', 'Business [42]') is None
        # Establish the baseline through the real matching-native assessment,
        # without generating a different business title.
        judge.rename = False
        e.submit(event('assistant_message', 'baseline', gen, 'same topic'))
        await e.drain()
        judge.rename = True
        assert store.business_matches('123', 'Business [42]') is True
        await clock.advance(600)  # Ownership checks span independent rename windows.
        if restart:
            await e.aclose()
            store.close()
            reopened = Store(tmp_path / 'state.db')
            store = reopened
            e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles, coalesce=0,
                         clock=clock, sleep=clock.sleep)
            await e.start()
            gen = e.new_work('123')
        human = 'Human chosen [42] do not rename'
        peer.view = replace(peer.view, name='[run] ' + human)
        if prefix_only_first:
            e.submit(Event('123', 'tool_message', 'tool', gen, 'tool done'))
            await e.drain()
            assert peer.view.name == '[run] ' + human
            assert store.business_matches('123', human) is False
        e.submit(event('assistant_message', 'a1', gen, 'new topic'))
        await e.drain()
        assert peer.view.name == '[done] ' + human
        assert not titles.calls and not titles.writes
        assert judge.calls[-1][2]['base_title'] == human
        assert judge.calls[-1][2]['title_projection_owned'] is False
        assert e.diagnostics['projection_business_unowned'] == 1
        # Another prefix-only update must not adopt the human name as automatic.
        e.submit(Event('123', 'user_message', 'u2', gen, 'continue'))
        await e.drain()
        e.submit(event('assistant_message', 'a2', gen, 'later topic'))
        await e.drain()
        assert e.rename_report()['pending_count'] == 1
        await clock.advance(600)
        assert not titles.calls and peer.view.name == '[done] ' + human
        assert store.business_matches('123', 'Business [42]') is True
    finally:
        await e.aclose()
        if reopened:
            reopened.close()


@pytest.mark.asyncio
async def test_known_projection_allows_real_topic_change_after_restart(setup, tmp_path):
    store, peer, scope = setup
    titles, judge = Titles(), Judge()
    e = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'one', gen, 'new topic'))
        await e.drain()
        assert store.business_matches('123', titles.proposal) is True
    finally:
        await e.aclose()
    store.close()
    reopened = Store(tmp_path / 'state.db')
    # Native repeated-title write can still be protected independently.
    titles.title = 'Business [42]'
    titles.proposal = 'Business [42] another topic'
    e = Consumer(vocabulary(), peer, judge, reopened, {'123': scope}, titles=titles, coalesce=0)
    await e.start()
    try:
        gen = e.new_work('123')
        e.submit(event('assistant_message', 'two', gen, 'another topic'))
        await e.drain()
        assert peer.view.name == '[done] Business [42] another topic'
        assert judge.calls[-1][2]['base_title'] == 'Business [42] new topic'
        assert reopened.business_matches('123', titles.proposal) is True
        assert len(titles.calls) == 2
    finally:
        await e.aclose()
        reopened.close()


def test_projection_storage_is_bounded_and_prefix_write_cannot_adopt(setup):
    store, _, _ = setup
    store.project_business('123', 'Original')
    store.project_business('123', 'Human')
    assert store.business_matches('123', 'Original') is True
    assert store.business_matches('123', 'Human') is False
    store.project_business('123', 'Automatic', overwrite=True)
    assert store.business_matches('123', 'Automatic') is True
    for n in range(255):
        store.project_business('thread-' + str(n), 'title')
    with pytest.raises(ValueError, match='business_projection_limit'):
        store.project_business('overflow', 'title')
    fingerprints = store.db.execute('SELECT fingerprint FROM business_projection').fetchall()
    assert all(len(row[0]) == 64 and 'Automatic' not in row[0] for row in fingerprints)
