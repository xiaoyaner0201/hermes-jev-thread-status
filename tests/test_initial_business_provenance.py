"""F3: first adoption and Store reopen cannot turn prefixes into rename authority."""
from dataclasses import replace

import pytest

from thread_status.config import parse
from thread_status.engine import Consumer, Event
from thread_status.store import Store
from test_tail_titles import Judge, Titles, event


@pytest.mark.asyncio
@pytest.mark.parametrize('manual', [False, True])
@pytest.mark.parametrize('restart', [False, True])
@pytest.mark.parametrize('already_prefixed', [False, True])
async def test_initial_prefix_requires_matching_native_business_provenance(setup, tmp_path, manual, restart,
                                                                          already_prefixed):
    store, peer, scope = setup
    cfg = parse({'auto_title': True, 'triggers': {'user_message': True, 'assistant_message': True},
                 'prefixes': [{'display': '[run]', 'description': 'running',
                               'triggers': {'user_message': 'direct'}}]})
    titles, judge = Titles(), Judge()
    base = 'Human chosen [42] do not rename' if manual else titles.title
    peer.view = replace(peer.view, name=('[run] ' if already_prefixed else '') + base)
    e = Consumer(cfg, peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
    reopened = None
    await e.start()
    try:
        gen = e.new_work('123')
        assert store.business_matches('123', base) is None
        assert e.submit(Event('123', 'user_message', 'u1', gen, 'continue', defer_semantic=True))
        await e.drain()
        assert peer.view.name == '[run] ' + base
        assert store.owned() == (() if already_prefixed else ('[run]',))
        assert store.business_matches('123', base) is None
        # Exercise the no-op prefix path too, even after an actual first write.
        assert e.submit(Event('123', 'user_message', 'u2', gen, 'continue again', defer_semantic=True))
        await e.drain()
        assert store.business_matches('123', base) is None
        assert not judge.calls and not titles.calls
        if restart:
            await e.aclose()
            store.close()
            reopened = Store(tmp_path / 'state.db')
            store = reopened
            assert store.business_matches('123', base) is None
            e = Consumer(cfg, peer, judge, store, {'123': scope}, titles=titles, coalesce=0)
            await e.start()
            gen = e.new_work('123')
        assert e.submit(event('assistant_message', 'a1', gen, 'new topic'))
        await e.drain()
        assert judge.calls[-1][2]['base_title'] == base
        assert judge.calls[-1][2]['title_projection_owned'] is not manual
        if manual:
            assert peer.view.name == '[run] ' + base
            assert not titles.calls and not titles.writes
            # Neither the prefix nor a mismatching native snapshot is provenance.
            assert store.business_matches('123', base) is None
            assert store.business_matches('123', 'Business [42]') is None
        else:
            assert peer.view.name == '[run] ' + titles.proposal
            assert len(titles.calls) == len(titles.writes) == 1
            assert store.business_matches('123', titles.proposal) is True
            assert e.diagnostics['title_projection_verified'] == 1
    finally:
        await e.aclose()
        if reopened:
            reopened.close()
