"""Conservative durable archival, separate from title classification.

Only trusted in-process publishers may supply Receipt objects. Models never supply
WorkFacts: an owned, scoped facts callback must re-read them at every gate. It need
not be a universal external ledger; unknown producers remain a concrete blocker.
"""
import asyncio
from dataclasses import dataclass
import inspect
import math
import time

RECOVERY_PHASES = ('writing', 'recover', 'blocked', 'watch')


@dataclass(frozen=True)
class Enrollment:
    thread: str
    guild: str
    parent: str
    task: str
    kind: str
    keep_open: bool


@dataclass(frozen=True)
class ThreadView:
    thread: str
    guild: str
    parent: str
    name: str
    kind: int
    locked: bool
    archived: bool
    manage_threads: bool
    parent_kind: int | None = None


@dataclass(frozen=True)
class WorkFacts:
    task: str
    ledger_revision: str
    active: int
    unconsumed: int
    unanswered: int
    keep_open: bool
    observed_through: str | None = '0'


@dataclass(frozen=True)
class Receipt:
    thread: str
    task: str
    publisher: str
    message: str
    delivered_at: float
    generation: int
    phase: str


def permitted(view, scope):
    if getattr(scope, 'platform', None) == 'telegram':
        from .telegram_scope import permitted_topic
        return permitted_topic(view, scope)
    return (scope is not None and view.thread == scope.thread and view.guild == scope.guild
            and view.parent == scope.parent and view.kind in (10, 11, 12)
            and view.manage_threads is True and view.locked is False)


class Closure:
    def __init__(self, store, peer, scopes, config, facts_provider, *, enabled=False,
                 exclusive_writer=False, clock=time.time, attempts=3, max_pages=20):
        self.store, self.peer, self.scopes, self.config = store, peer, dict(scopes), config
        self.facts_provider = facts_provider
        self.enabled, self.exclusive_writer, self.clock = enabled, exclusive_writer, clock
        self.attempts, self.max_pages = attempts, max_pages
        self.generations = {}
        self.restored = set(store.candidates())

    def set_generation(self, thread, generation):
        self.generations[thread] = generation

    def thread_config(self, thread):
        return self.config.for_scope(self.scopes.get(thread))

    def invalidate(self, thread, reason):
        self.generations[thread] = self.generations.get(thread, 0) + 1
        row = self.store.candidates().get(thread)
        if row and row.get('phase') in RECOVERY_PHASES:
            row.update(phase='recover', recovery_reason=reason, failures=0)
            self.store.put(thread, row)
        else:
            self.store.outcome(thread, reason)

    async def _facts(self, scope, through='0', *, later_activity=False):
        value = self.facts_provider(scope)
        if inspect.isawaitable(value):
            value = await value
        return (type(value) is WorkFacts and value.task == scope.task and bool(value.ledger_revision)
                and ((value.observed_through is None and not later_activity)
                     or (type(value.observed_through) is str and value.observed_through.isascii()
                         and value.observed_through.isdigit() and int(value.observed_through) >= int(through)))
                and value.keep_open is False and all(type(n) is int and n == 0
                for n in (value.active, value.unconsumed, value.unanswered)))

    async def _allowed(self, thread, through='0'):
        scope = self.scopes.get(thread)
        if (not self.enabled or not self.exclusive_writer or scope is None
                or scope.kind != 'task' or scope.keep_open or not await self._facts(scope, through)):
            return False
        return permitted(await self.peer.get_thread(thread), scope)

    async def consider(self, prefix, decision, receipt, *, valid=None):
        valid = valid or (lambda: True)
        if (not valid() or type(receipt) is not Receipt or receipt.phase != 'final' or not prefix.auto_close
                or not decision.complete or not decision.close
                or receipt.generation != self.generations.get(receipt.thread)
                or type(receipt.delivered_at) not in (int, float)
                or not 0 < receipt.delivered_at <= self.clock()
                or not receipt.message.isascii() or not receipt.message.isdigit()
                or receipt.thread not in self.scopes or receipt.task != self.scopes[receipt.thread].task):
            return False
        config = self.thread_config(receipt.thread)
        if prefix not in config.prefixes:
            return False
        existing = self.store.candidates().get(receipt.thread)
        if existing and existing['phase'] in RECOVERY_PHASES:
            # A new assessment cannot replace the sole journal of a possible
            # remote write. Recover it before accepting fresh archive authority.
            self.store.record_result(receipt.thread, 'recovery_pending')
            return False
        try:
            async with asyncio.timeout(15):
                if not await self._allowed(receipt.thread, receipt.message):
                    return False
        except Exception:
            latest = self.store.candidates().get(receipt.thread)
            if latest and latest['phase'] in RECOVERY_PHASES:
                self.store.record_result(receipt.thread, 'eligibility_unknown')
            else:
                self.store.outcome(receipt.thread, 'eligibility_unknown')
            return False
        if (not valid() or receipt.generation != self.generations.get(receipt.thread)
                or config.revision != self.thread_config(receipt.thread).revision):
            return False
        try:
            due = receipt.delivered_at + prefix.delay
            if not math.isfinite(due):
                return False
        except OverflowError:
            return False
        existing = self.store.candidates().get(receipt.thread)
        if existing and existing['phase'] in RECOVERY_PHASES:
            self.store.record_result(receipt.thread, 'recovery_pending')
            return False
        self.store.put(receipt.thread, {'config': config.revision, 'generation': receipt.generation,
            'message': receipt.message, 'due': due,
            'display': prefix.display, 'task': receipt.task, 'failures': 0, 'phase': 'pending'})
        self.restored.discard(receipt.thread)
        return True

    async def _new_messages(self, thread, boundary):
        cursor = boundary
        for _ in range(self.max_pages):
            page = await self.peer.page(thread, cursor)
            if type(page) is not list or len(page) > 100:
                raise ValueError('invalid_message_page')
            if not page:
                return False
            ids = [int(message['id']) for message in page]
            if min(ids) <= int(cursor) or ids != sorted(set(ids)):
                raise ValueError('invalid_message_cursor')
            # Unknown bot status and unknown new bot work are unsafe, not silently ignored.
            if any(message.get('bot') is not True for message in page):
                return True
            if not await self._facts(self.scopes[thread], str(max(ids)), later_activity=True):
                return True
            cursor = str(max(ids))
            if len(page) < 100:
                return False
        raise ValueError('pagination_budget_exhausted')

    def _current(self, thread, row):
        return (self.enabled and self.exclusive_writer and self.thread_config(thread).revision == row['config'] and self.generations.get(thread) == row['generation']
                and self.store.candidates().get(thread) == row)

    async def _recover(self, thread, row):
        generation, revision = self.generations.get(thread), self.thread_config(thread).revision
        def current():
            return (self.enabled and self.exclusive_writer
                    and self.generations.get(thread) == generation and self.thread_config(thread).revision == revision
                    and self.store.candidates().get(thread) == row)
        if not current():
            return
        view = await self.peer.get_thread(thread)
        if not current():
            return
        if not permitted(view, self.scopes.get(thread)):
            raise ValueError('recovery_permission_unknown')
        if view.archived:
            await self.peer.archive(thread, False)
            if not current():
                return
        actual = await self.peer.get_thread(thread)
        if not current():
            return
        if not permitted(actual, self.scopes.get(thread)) or actual.archived:
            raise ValueError('recovery_get_failed')
        self.store.outcome(thread, 'reopened_verified')

    async def _execute(self, thread, row):
        if self.store.candidates().get(thread) != row:
            return
        if not self.enabled or not self.exclusive_writer:
            if row['phase'] in RECOVERY_PHASES:
                if row['phase'] != 'blocked':
                    row.update(phase='blocked', blocked_reason='authority_unavailable', failures=0)
                    self.store.put(thread, row)
                self.store.record_result(thread, 'archive_disabled_or_writer_conflict')
            else:
                self.store.outcome(thread, 'archive_disabled_or_writer_conflict')
            return
        if row['phase'] == 'blocked':
            if row.get('blocked_reason') != 'authority_unavailable' and thread not in self.restored:
                return  # Retry budget requires new evidence, authority restoration or restart.
            row.update(phase='recover', failures=0)
            self.store.put(thread, row)
        if row['phase'] == 'needs_revalidation':
            return
        if row['phase'] in ('recover', 'writing') or (row['phase'] == 'watch'
                and (thread in self.restored or not self._current(thread, row))):
            row['phase'] = 'recover'
            self.store.put(thread, row)
            self.restored.discard(thread)
            await self._recover(thread, row)
            return
        if row['phase'] == 'watch':
            activity = await self._new_messages(thread, row['message'])
            # History/facts may be an earlier snapshot. Never retire or replace
            # the recovery journal on the strength of a pre-await ownership check.
            if not self._current(thread, row):
                return
            if activity:
                await self._recover(thread, row)
            elif self.clock() > row['watch_until']:
                self.store.outcome(thread, 'archived_verified')
            return
        if thread in self.restored:
            row['phase'] = 'needs_revalidation'
            self.store.put(thread, row)
            self.store.record_result(thread, 'restart_requires_revalidation')
            return
        if not self._current(thread, row):
            self.store.outcome(thread, 'stale_candidate')
            return
        if self.clock() < row['due']:
            return
        allowed = await self._allowed(thread, row['message'])
        if not self._current(thread, row):
            return
        activity = await self._new_messages(thread, row['message']) if allowed else False
        if not self._current(thread, row):
            return
        if not allowed or activity:
            self.store.outcome(thread, 'new_activity_or_ineligible')
            return
        if not self._current(thread, row):
            return
        # A separate final fetch/permission + ledger check immediately precedes the PATCH.
        if not await self._allowed(thread, row['message']) or not self._current(thread, row):
            return
        final_view = await self.peer.get_thread(thread)
        if (not permitted(final_view, self.scopes.get(thread))
                or not await self._facts(self.scopes[thread], row['message']) or not self._current(thread, row)):
            return
        if not final_view.archived:
            row['phase'] = 'writing'
            self.store.put(thread, row)  # Persist uncertain-write recovery intent BEFORE PATCH.
            await self.peer.archive(thread, True)  # No locked/name/tags/parent fields.
        verified = await self.peer.get_thread(thread)
        if not verified.archived:
            raise ValueError('archive_get_failed')
        if not self._current(thread, row):
            latest = self.store.candidates().get(thread)
            if latest and latest['phase'] in RECOVERY_PHASES:
                await self._recover(thread, latest)
            return
        activity = await self._new_messages(thread, row['message'])
        if not self._current(thread, row):
            return
        if activity:
            await self._recover(thread, row)
            return
        row.update(phase='watch', watch_until=self.clock() + 2700)
        self.store.put(thread, row)
        self.store.record_result(thread, 'archived_verified')

    async def tick(self):
        for thread, row in self.store.candidates().items():
            try:
                async with asyncio.timeout(20):
                    await self._execute(thread, row)
            except asyncio.CancelledError:
                raise
            except Exception:
                # An uncertain write is never called success. Bound repeated failures.
                latest = self.store.candidates().get(thread)
                if latest != row:
                    continue
                row['failures'] += 1
                if row['failures'] >= self.attempts:
                    if row['phase'] in RECOVERY_PHASES:
                        row.update(phase='blocked', blocked_reason='retry_exhausted')
                        self.store.put(thread, row)
                        self.store.record_result(thread, 'archive_failed')
                    else:
                        self.store.outcome(thread, 'archive_failed')
                elif thread in self.store.candidates():
                    self.store.put(thread, row)
