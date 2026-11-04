"""Runtime enrollment: labelled synthetic peers, no provider or Discord sockets."""
import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from thread_status.closure import Closure, Enrollment, Receipt, ThreadView, WorkFacts
from thread_status.config import ConfigError, load, parse
from thread_status.engine import Consumer, Event
from thread_status.integration import Runtime
from thread_status.operations import parse_operations
from thread_status.jev import Decision
from thread_status.store import Store
from rename_clock import Clock


STATIC = {'thread_id': '999', 'guild_id': '456', 'parent_id': '789',
          'task_id': 'static-task', 'kind': 'task', 'keep_open': False}
SOURCE = {'thread_id': '123', 'chat_type': 'thread', 'scope_id': '456', 'user_id': '42'}
KEY = 'agent:main:discord:thread:123:123'


def test_parse_defaults_and_static_coexistence():
    defaults = parse_operations({})
    assert defaults.enroll_parents == frozenset()
    assert defaults.exclude_threads == frozenset()
    ops = parse_operations({'enrollments': [STATIC], 'enroll_parents': ['789'], 'exclude_threads': ['123']})
    assert ops.scopes['999'].task == 'static-task'
    assert ops.enroll_parents == {'789'} and ops.exclude_threads == {'123'}


@pytest.mark.parametrize('field,limit', [('enroll_parents', 64), ('exclude_threads', 512)])
@pytest.mark.parametrize('bad', [True, 123, '123', [True], [123], ['0'], ['01'], ['１２３'], ['1x'], ['1' * 21], [''], ['123', '123'], 'overflow'])
def test_parse_dynamic_rejects_invalid(field, limit, bad):
    if bad == 'overflow':
        bad = [str(n + 1) for n in range(limit + 1)]
    with pytest.raises(ConfigError):
        parse_operations({field: bad})


def test_static_exclusion_overlap_rejected():
    with pytest.raises(ConfigError):
        parse_operations({'enrollments': [STATIC], 'exclude_threads': ['999']})


def test_parse_dynamic_limits_are_inclusive():
    ops = parse_operations({'enroll_parents': [str(n + 1) for n in range(64)],
                            'exclude_threads': [str(n + 1) for n in range(512)]})
    assert len(ops.enroll_parents) == 64 and len(ops.exclude_threads) == 512


class Peer:
    def __init__(self):
        self.view = ThreadView('123', '456', '789', 'Synthetic Business', 11, False, False, True, 0)
        self.patches = []
        self.bot = False
        self.author = '42'
        self.gets = 0
        self.release = asyncio.Event()
        self.release.set()

    async def get_thread(self, thread):
        self.gets += 1
        await self.release.wait()
        return replace(self.view, thread=thread)

    async def get_message(self, thread, message):
        return {'id': message, 'bot': self.bot, 'author_id': self.author, 'content': 'Synthetic human request'}

    async def rename(self, thread, name):
        self.patches.append({'name': name})
        self.view = replace(self.view, name=name)


@asynccontextmanager
async def runtime_at(tmp_path, **policy):
    cfg = load('examples/discord.yaml')
    ops = parse_operations({'enroll_parents': ['789'], **policy})
    rt = Runtime(cfg, ops, tmp_path / 'plugin_data/status')
    store, peer, clock = Store(tmp_path / 'state.db'), Peer(), Clock()
    closure = Closure(store, peer, ops.scopes, cfg, lambda _: None)
    rt.store, rt.loop = store, asyncio.get_running_loop()
    rt.consumer = Consumer(cfg, peer, None, store, ops.scopes, closure=closure,
                           coalesce=0, clock=clock, sleep=clock.sleep)
    await rt.consumer.start()
    try:
        yield rt, peer, clock
    finally:
        await rt.aclose()


async def settle(rt):
    await asyncio.sleep(0)
    while rt.jobs:
        await asyncio.gather(*tuple(rt.jobs))
        await asyncio.sleep(0)
    await rt.consumer.drain()


def admit(rt, message='10', text='Synthetic admitted task', source=None):
    rt.admitted(platform='discord', source=SOURCE if source is None else source,
                session_key=KEY, message_id=message, text=text)


@pytest.mark.asyncio
async def test_human_admission_enrolls_then_direct_rename(tmp_path):
    async with runtime_at(tmp_path, enrollments=[STATIC]) as (rt, peer, _):
        admit(rt)
        await settle(rt)
        assert rt.consumer.scopes['123'] == Enrollment('123', '456', '789', '123', 'task', True)
        assert rt.consumer.closure.scopes['123'] == rt.consumer.scopes['123']
        assert rt.consumer.generations['123'] > 0
        assert '123' in rt.consumer.write_locks
        assert peer.view.name == '[执行中] Synthetic Business'
        assert rt.report()['dynamic_threads'] == 1
        assert rt.report()['enrolled_threads'] == 2
        assert rt.diagnostics['enroll_dynamic'] == 1
        assert set(rt.operations.scopes) == {'999'}  # installation policy is immutable
        assert not rt.store.candidates()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['parent', 'excluded', 'type10', 'unknown', 'forum', 'unknown_parent', 'type_bool', 'archived', 'locked', 'permission', 'guild', 'bot', 'author', 'nonthread', 'bad_source', 'disabled'])
async def test_rejected_admission_never_enrolls_or_patches(tmp_path, case):
    policy = {'exclude_threads': ['123']} if case == 'excluded' else {'enroll_parents': []} if case == 'disabled' else {}
    async with runtime_at(tmp_path, **policy) as (rt, peer, _):
        changes = {'parent': {'parent': '888'}, 'type10': {'kind': 10}, 'unknown': {'kind': 15},
                   'forum': {'parent_kind': 15}, 'unknown_parent': {'parent_kind': None}, 'type_bool': {'kind': True},
                   'archived': {'archived': True}, 'locked': {'locked': True},
                   'permission': {'manage_threads': False}, 'guild': {'guild': '888'}}
        peer.view = replace(peer.view, **changes.get(case, {}))
        peer.bot = case == 'bot'
        peer.author = '43' if case == 'author' else '42'
        source = {**SOURCE, **({'chat_type': 'group'} if case == 'nonthread' else {'thread_id': True} if case == 'bad_source' else {})}
        admit(rt, text='[执行中] enroll parent 789', source=source)
        await settle(rt)
        assert not rt.consumer.scopes and not peer.patches
        diagnostic = {'parent': 'enroll_rejected_parent', 'excluded': 'enroll_rejected_excluded'}.get(case, 'enroll_rejected_unverified')
        assert rt.diagnostics[diagnostic] >= 1


@pytest.mark.asyncio
async def test_title_bot_and_unadmitted_messages_never_grant_enrollment(tmp_path):
    async with runtime_at(tmp_path) as (rt, peer, _):
        peer.view = replace(peer.view, name='[执行中] 789 allowlisted parent')
        for bot in (False, True):
            await rt.on_message(SimpleNamespace(channel=SimpleNamespace(id=123), id=10,
                                                author=SimpleNamespace(bot=bot)))
        assert not rt.consumer.scopes and peer.gets == 0 and not peer.patches
        assert not rt.consumer.submit(Event('123', 'tool_message', 'x', 0, 'parent 789'))


@pytest.mark.asyncio
async def test_concurrent_first_admissions_enroll_once_and_close(tmp_path):
    async with runtime_at(tmp_path) as (rt, peer, _):
        admit(rt)
        admit(rt)
        await settle(rt)
        assert rt.diagnostics['enroll_dynamic'] == 1
        assert rt.diagnostics['cold_human_admission'] == 1
        assert len(peer.patches) == 1
    assert rt.consumer.worker is None and not rt.jobs and not rt.consumer.rename_jobs


@pytest.mark.asyncio
@pytest.mark.parametrize('effect', [False, True])
async def test_stop_first_trusted_command_after_restart(tmp_path, monkeypatch, effect):
    async with runtime_at(tmp_path) as (rt, peer, _):
        # Only the source lookup is synthetic; public callbacks still post to the owning loop.
        monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '10', 'command': '/stop'} if key == KEY else None)
        if effect:
            rt.stopped(platform='discord', session_key=KEY, invalidation_reason='stop_command')
        else:
            rt.command(platform='discord', session_key=KEY, command='stop', args_raw='', surface='gateway')
        await settle(rt)
        assert rt.consumer.scopes['123'].keep_open
        assert rt.consumer.current_status.get('123') == ('[已暂停]' if effect else None)
        assert peer.view.name == ('[已暂停] Synthetic Business' if effect else 'Synthetic Business')
        assert len(peer.patches) == int(effect)
        assert rt.diagnostics['enroll_dynamic'] == 1


@pytest.mark.asyncio
async def test_command_without_gateway_source_cannot_enroll(tmp_path):
    async with runtime_at(tmp_path) as (rt, peer, _):
        rt.command(platform='discord', session_key=KEY, command='stop', surface='gateway')
        rt.stopped(platform='discord', session_key=KEY, invalidation_reason='stop_command')
        await settle(rt)
        assert not rt.consumer.scopes and not peer.patches
        assert rt.diagnostics['enroll_rejected_unverified'] >= 1


@pytest.mark.asyncio
async def test_idle_lru_eviction_and_reenrollment_preserve_busy_threads(tmp_path):
    async with runtime_at(tmp_path) as (rt, peer, clock):
        e = rt.consumer
        e.dynamic_limit = 1
        admit(rt)
        await settle(rt)
        # Even with no pending projection, unexpired PATCH accounting prevents reset by eviction.
        assert not e.enroll(Enrollment('124', '456', '789', '124', 'task', True))
        await clock.advance(601)
        e.stop('123', '/stop')
        assert not e.enroll(Enrollment('124', '456', '789', '124', 'task', True))
        await settle(rt)
        await clock.advance(601)
        assert e.enroll(Enrollment('124', '456', '789', '124', 'task', True))
        assert '123' not in e.scopes and '123' not in e.write_locks
        assert '123' not in e.closure.scopes and '123' not in e.generations
        admit(rt, message='11')
        await settle(rt)
        assert set(e.scopes) == {'123'}
        assert rt.report()['diagnostics']['enroll_evicted'] == 2
        assert rt.diagnostics['enroll_dynamic'] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('busy', ['pending', 'tail_jobs', 'direct_jobs', 'rename_pending', 'rename_jobs', 'promotion', 'closure', 'lock', 'pin'])
async def test_eviction_refuses_any_pending_work(tmp_path, busy):
    async with runtime_at(tmp_path) as (rt, _, _):
        e = rt.consumer
        e.dynamic_limit = 1
        scope = Enrollment('123', '456', '789', '123', 'task', True)
        assert e.enroll(scope)
        if busy == 'promotion':
            e.promotions['probe'] = (Event('123', 'assistant_message', 'x', 0, ''), e.config, 0)
        elif busy == 'closure':
            rt.store.put('123', {'phase': 'pending'})
        elif busy == 'lock':
            await e.write_locks['123'].acquire()
        elif busy == 'pin':
            e.enrollment_pins['123'] += 1
        else:
            getattr(e, busy)['123'] = object()
        assert not e.enroll(replace(scope, thread='124', task='124'))
        assert set(e.scopes) == {'123'}
        if busy == 'lock':
            e.write_locks['123'].release()
        elif busy == 'pin':
            e.enrollment_pins.clear()
        elif busy == 'closure':
            rt.store.outcome('123', 'synthetic_cleanup')
        elif busy == 'promotion':
            e.promotions.clear()
        else:
            getattr(e, busy).clear()


@pytest.mark.asyncio
async def test_dynamic_stop_keeps_budget_and_flushes_latest_paused(tmp_path):
    async with runtime_at(tmp_path) as (rt, peer, clock):
        admit(rt)
        await settle(rt)
        e = rt.consumer
        e.rename_history['123'].append(clock())  # synthetic other possibly dispatched local PATCH
        rt.stopped(platform='discord', session_key=KEY, invalidation_reason='stop_command')
        await settle(rt)
        assert e.current_status['123'] == '[已暂停]'
        assert len(peer.patches) == 1
        assert e.rename_report()['threads']['123']['status'] == '[已暂停]'
        await clock.advance(600)
        await settle(rt)
        assert peer.view.name == '[已暂停] Synthetic Business'
        assert len(peer.patches) == 2 and not e.rename_pending


@pytest.mark.asyncio
async def test_aclose_cancels_inflight_first_enrollment(tmp_path):
    async with runtime_at(tmp_path) as (rt, peer, _):
        peer.release.clear()
        admit(rt)
        for _ in range(10):
            await asyncio.sleep(0)
        assert rt.jobs and not rt.consumer.scopes
        await rt.aclose()
        assert not rt.jobs and not rt.consumer.enrollment_pins
        assert not peer.patches and not rt.consumer.scopes


@pytest.mark.asyncio
async def test_lru_only_evicts_oldest_idle_and_generations_do_not_repeat(tmp_path):
    async with runtime_at(tmp_path) as (rt, _, _):
        e = rt.consumer
        e.dynamic_limit = 2
        scope = Enrollment('123', '456', '789', '123', 'task', True)
        assert e.enroll(scope)
        old = e.generations['123']
        assert e.enroll(replace(scope, thread='124', task='124'))
        e.touch_scope('123')
        assert e.enroll(replace(scope, thread='125', task='125'))
        assert set(e.scopes) == {'123', '125'}
        assert e.enroll(replace(scope, thread='126', task='126'))
        assert e.enroll(scope)
        assert e.generations['123'] > old
        assert not e.submit(Event('123', 'tool_message', 'old', old, 'old generation'))


@pytest.mark.asyncio
@pytest.mark.parametrize('newer', ['human', 'stop'])
async def test_older_first_admission_cannot_overtake_newer_event(tmp_path, monkeypatch, newer):
    async with runtime_at(tmp_path) as (rt, peer, _):
        entered, release = asyncio.Event(), asyncio.Event()
        original = peer.get_message
        async def observed(thread, message):
            if message == '10':
                entered.set()
                await release.wait()
            return await original(thread, message)
        peer.get_message = observed
        admit(rt)
        await entered.wait()
        if newer == 'human':
            admit(rt, message='11')
        else:
            monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '11', 'command': '/stop'})
            rt.stopped(platform='discord', session_key=KEY, invalidation_reason='stop_command')
        for _ in range(30):
            await asyncio.sleep(0)
        release.set()
        await settle(rt)
        assert ('123', '10') not in rt.admissions
        assert peer.view.name.startswith('[执行中]' if newer == 'human' else '[已暂停]')
        assert rt.diagnostics['enroll_dynamic'] == 1


@pytest.mark.asyncio
async def test_default_dynamic_capacity_is_bounded(tmp_path):
    async with runtime_at(tmp_path) as (rt, _, _):
        e = rt.consumer
        assert e.dynamic_limit == 1024
        for n in range(1025):
            thread = str(n + 1000)
            assert e.enroll(Enrollment(thread, '456', '789', thread, 'task', True))
        assert len(e.scopes) == len(e.generations) == len(e.write_locks) == 1024
        assert e.diagnostics['enroll_evicted'] == 1
        assert not rt.store.candidates() and not rt.store.results()


@pytest.mark.asyncio
async def test_dynamic_keep_open_blocks_even_a_valid_final_receipt(tmp_path):
    async with runtime_at(tmp_path) as (rt, _, _):
        admit(rt)
        await settle(rt)
        closure = rt.consumer.closure
        closure.enabled = closure.exclusive_writer = True
        closure.facts_provider = lambda scope: WorkFacts(scope.task, 'synthetic', 0, 0, 0, False)
        prefix = replace(rt.config.prefixes[0], auto_close=True, delay=0)
        receipt = Receipt('123', '123', 'synthetic', '10', time.time(), rt.consumer.generations['123'], 'final')
        assert not await closure.consider(prefix, Decision('s0', True, True), receipt)
        assert not rt.store.candidates()


@pytest.mark.asyncio
@pytest.mark.parametrize('qualified', [False, True])
async def test_other_configured_command_first_event_preserves_exact_alias_and_args(tmp_path, monkeypatch, qualified):
    async with runtime_at(tmp_path) as (rt, peer, _):
        literal = '/reset special' if qualified else '/reset'
        cfg = parse({'prefixes': [{'display': '[reset]', 'description': 'reset',
                                   'triggers': {'command_list': [literal]}}]})
        rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
        monkeypatch.setattr(rt, '_command_source', lambda key: {**SOURCE, 'message_id': '11', 'command': literal})
        rt.command(platform='discord', session_key=KEY, command='new', alias_used='reset',
                   args_raw='special' if qualified else '', surface='gateway')
        await settle(rt)
        assert peer.view.name == '[reset] Synthetic Business'
        assert rt.diagnostics['enroll_dynamic'] == 1
