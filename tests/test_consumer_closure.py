"""Synthetic Discord peer and trusted work ledger, never a live bot."""
import asyncio
from dataclasses import replace
import pytest
from thread_status.config import parse

from thread_status.engine import Consumer, Event
from thread_status.closure import Closure, ThreadView, WorkFacts, Receipt
from thread_status.jev import Decision
from rename_clock import Clock


def config(delay=0, user=True):
    return parse({'triggers': {'user_message': user, 'tool_message': True, 'assistant_message': True}, 'prefixes': [
        {'display': '[paused]', 'description': 'halt', 'triggers': {'command_list': ['/stop']}},
        {'display': '[run]', 'description': 'running', 'triggers': {'user_message': 'direct', 'tool_message': 'jev'}},
        {'display': '[done]', 'description': 'done', 'triggers': {'assistant_message': 'jev'}, 'auto_close': True, 'auto_close_delay_seconds': delay}]})


class SyntheticDiscord:
    def __init__(self):
        self.view = ThreadView('123', 'g', 'p', 'Business [42]', 11, False, False, True)
        self.patches = []
        self.pages = [[]]
        self.page_calls = []
        self.fail_patch = False
        self.fail_get = False
        self.before_patch = None

    async def get_thread(self, thread):
        if self.fail_get:
            raise OSError('synthetic GET failure')
        assert thread == '123'
        return self.view

    async def rename(self, thread, name):
        if self.fail_patch:
            raise OSError('synthetic PATCH failure')
        self.patches.append({'name': name})
        self.view = replace(self.view, name=name)

    async def archive(self, thread, archived):
        if self.before_patch:
            await self.before_patch()
        if self.fail_patch:
            raise OSError('synthetic PATCH failure')
        self.patches.append({'archived': archived})
        self.view = replace(self.view, archived=archived)

    async def page(self, thread, after):
        self.page_calls.append(after)
        return self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]

    async def get_message(self, thread, message):
        return {'id': message, 'author_id': 'bot', 'bot': True, 'content': 'synthetic final'}


class SyntheticJev:
    def __init__(self):
        self.calls = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def decide(self, c, candidates, state):
        self.calls.append((c.revision, candidates, state))
        self.entered.set()
        await self.release.wait()
        return Decision('s0', True, True)

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_coalescing_stale_stop_and_final_not_lost(setup):
    store, peer, scope = setup
    jev = SyntheticJev()
    e = Consumer(config(), peer, jev, store, {'123': scope}, coalesce=0)
    await e.start()
    generation = e.new_work('123')
    jev.release.clear()
    e.submit(Event('123', 'tool_message', 'tool1', generation, 'synthetic tool'))
    await jev.entered.wait()
    e.stop('123', '/stop')
    e.submit(Event('123', 'assistant_message', 'late', generation, 'old final', phase='final'))
    jev.release.set()
    await e.drain()
    assert peer.view.name == '[paused] Business [42]'
    assert '[done]' not in str(peer.patches)
    generation = e.new_work('123')
    for n in range(50):
        e.submit(Event('123', 'tool_message', f't{n}', generation, str(n)))
    e.submit(Event('123', 'assistant_message', 'final', generation, 'synthetic final', phase='final'))
    await e.drain()
    assert peer.view.name == '[done] Business [42]'
    assert len(jev.calls) <= 3
    assert any(call[2]['phase'] == 'final' for call in jev.calls)
    await e.aclose()
    assert e.worker is None


@pytest.mark.asyncio
async def test_config_change_invalidates_inflight(setup):
    store, peer, scope = setup
    jev = SyntheticJev()
    jev.release.clear()
    e = Consumer(config(), peer, jev, store, {'123': scope}, coalesce=0)
    await e.start()
    generation = e.new_work('123')
    e.submit(Event('123', 'assistant_message', 'x', generation, 'final'))
    await jev.entered.wait()
    e.configure(config(delay=20))
    jev.release.set()
    await e.drain()
    assert not peer.patches
    await e.aclose()


@pytest.mark.asyncio
async def test_dedup_and_human_rename_historical_prefix(setup):
    store, peer, scope = setup
    store.own('[old]')
    peer.view = replace(peer.view, name='[old] [42] Human rename')
    e = Consumer(config(), peer, SyntheticJev(), store, {'123': scope}, coalesce=0)
    await e.start()
    gen = e.new_work('123')
    event = Event('123', 'user_message', 'u1', gen, 'request')
    e.submit(event)
    e.submit(event)
    await e.drain()
    assert peer.view.name == '[run] [42] Human rename'
    assert len(peer.patches) == 1
    await e.aclose()


@pytest.mark.asyncio
async def test_failure_and_queue_bounds(setup):
    store, peer, scope = setup
    peer.fail_patch = True
    clock = Clock()
    e = Consumer(config(), peer, SyntheticJev(), store, {'123': scope}, coalesce=0, attempts=2,
                 clock=clock, sleep=clock.sleep)
    await e.start()
    g = e.new_work('123')
    for i in range(3000):
        e.submit(Event('123', 'tool_message', str(i), g, 'x'))
    await e.drain()
    assert len(e.seen) <= 1024 and len(e.pending) <= 128
    assert e.diagnostics['rename_attempt_failed'] == 1
    assert e.diagnostics['rename_failed'] == 0
    await clock.advance(120)
    assert e.diagnostics['rename_failed'] == 1
    await e.aclose()


def facts():
    return WorkFacts('task-1', 'trusted-ledger-v1', 0, 0, 0, False, '999')


def receipt(generation=1):
    return Receipt('123', 'task-1', 'pub', '10', 100.0, generation, 'final')


def closing(setup, *, work=None, handover=True, now=None):
    store, peer, scope = setup
    c = Closure(store, peer, {'123': scope}, config(), work or (lambda _: facts()),
                enabled=True, exclusive_writer=handover, clock=now or (lambda: 101.0))
    c.set_generation('123', 1)
    return c


@pytest.mark.asyncio
async def test_closes_only_with_receipt_independent_judgments_and_scope(setup):
    store, peer, scope = setup
    c = closing(setup)
    p = config().prefixes[-1]
    assert not await c.consider(p, Decision('s0', True, True), None)
    assert not await c.consider(p, Decision('s0', False, True), receipt())
    assert not await c.consider(p, Decision('s0', True, False), receipt())
    assert await c.consider(p, Decision('s0', True, True), receipt())
    await c.tick()
    assert peer.patches == [{'archived': True}]
    assert store.results()['123'] == 'archived_verified'
    await c.tick()
    assert len(peer.patches) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['pending', 'unknown', 'locked', 'parent', 'intake', 'keep', 'handover', 'stage', 'future'])
async def test_closure_blockers(setup, case):
    store, peer, scope = setup
    work = (lambda _: replace(facts(), unconsumed=1)) if case == 'pending' else (lambda _: None) if case == 'unknown' else None
    c = closing(setup, work=work, handover=case != 'handover')
    if case in ('intake', 'keep'):
        c.scopes['123'] = replace(scope, kind='intake' if case == 'intake' else 'task', keep_open=case == 'keep')
    if case in ('locked', 'parent'):
        peer.view = replace(peer.view, locked=case == 'locked', kind=0 if case == 'parent' else 11)
    r = replace(receipt(), phase='stage' if case == 'stage' else 'final', delivered_at=102.0 if case == 'future' else 100.0)
    assert not await c.consider(config().prefixes[-1], Decision('s0', True, True), r)
    await c.tick()
    assert not peer.patches


@pytest.mark.asyncio
async def test_human_cancel_even_title_off_and_restart(setup):
    store, peer, _ = setup
    c = closing(setup, now=lambda: 100.0)
    p = config(delay=180).prefixes[-1]
    c.config = config(delay=180)
    assert await c.consider(p, Decision('s0', True, True), receipt())
    c2 = closing(setup, now=lambda: 500)
    c2.config = c.config
    await c2.tick()  # Restart lacks fresh generation/work receipt binding; no automatic authority restoration.
    assert not peer.patches
    assert store.results()['123'] == 'restart_requires_revalidation'
    c2.set_generation('123', 1)
    assert await c2.consider(p, Decision('s0', True, True), receipt())
    c2.invalidate('123', 'human_activity')
    await c2.tick()
    assert not peer.patches


@pytest.mark.asyncio
async def test_pagination_get_patch_failure_and_retry_bound(setup):
    store, peer, _ = setup
    c = closing(setup)
    peer.pages = [[{'id': str(n), 'bot': True} for n in range(11, 111)], [{'id': '111', 'bot': False}]]
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    await c.tick()
    assert len(peer.page_calls) == 2 and not peer.patches
    peer.pages = [[]]
    peer.fail_patch = True
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    original = peer.archive
    async def uncertain_patch(thread, archived):
        try:
            await original(thread, archived)
        finally:
            peer.fail_get = True  # Recovery cannot establish that the failed PATCH left it open.
    peer.archive = uncertain_patch
    for _ in range(10):
        await c.tick()
    assert store.results()['123'] == 'archive_failed'
    assert store.candidates()['123']['phase'] == 'blocked'


@pytest.mark.asyncio
async def test_archive_get_failure_never_reports_success(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    original = peer.archive
    async def write(thread, archived):
        await original(thread, archived)
        peer.fail_get = True
    peer.archive = write
    for _ in range(5):
        await c.tick()
    assert store.results()['123'] != 'archived_verified'


@pytest.mark.asyncio
async def test_concurrent_activity_recovers(setup):
    store, peer, _ = setup
    c = closing(setup)
    assert await c.consider(config().prefixes[-1], Decision('s0', True, True), receipt())
    async def activity():
        c.invalidate('123', 'human_activity')
        peer.before_patch = None
    peer.before_patch = activity
    await c.tick()
    assert peer.patches == [{'archived': True}, {'archived': False}]
    assert not peer.view.archived
