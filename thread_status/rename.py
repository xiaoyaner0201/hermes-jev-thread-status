"""Consumer-owned, per-thread latest-wins Discord name projection scheduler."""
import asyncio
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace
import math
from datetime import timedelta

# Observed in a live trial: direct running + final feedback used both renames;
# /stop hit HTTP 429 (shared scope). Discord's channel name limit is shared
# across ALL clients. Reserve local slots for every possibly dispatched name PATCH.
RENAME_WINDOW_SECONDS = 600
RENAME_LIMIT = 2
RENAME_BACKOFF_MIN_SECONDS = 120
RENAME_CIRCUIT_MAX_SECONDS = 8 * RENAME_WINDOW_SECONDS
RENAME_WRITE_TIMEOUT = 10


@dataclass(frozen=True)
class Projection:
    event: object
    config: object
    prefix: object
    base: str | None
    expected: str | None
    valid: object
    business_lineage: object = None
    business_token: object = None


class RenameScheduler:
    def _rename_policy(self, thread):
        if thread.startswith('telegram:'):
            from .telegram_policy import TELEGRAM_RENAME_WINDOW_SECONDS, TELEGRAM_RENAME_LIMIT
            return TELEGRAM_RENAME_WINDOW_SECONDS, TELEGRAM_RENAME_LIMIT
        return RENAME_WINDOW_SECONDS, RENAME_LIMIT

    def _init_renames(self, clock, sleep):
        self.clock, self.sleep = clock, sleep
        self.rename_history = defaultdict(deque)
        self.rename_failures = Counter()
        self.rename_backoff_until = {}
        self.rename_circuit_until = {}
        self.rename_circuit_opens = Counter()
        self.rename_pending = {}
        self.rename_jobs = {}
        self.rename_active = set()

    def _rename_due(self, thread):
        now = self.clock()
        history = self.rename_history[thread]
        window, limit = self._rename_policy(thread)
        while history and history[0] <= now - window:
            history.popleft()
        budget_due = history[0] + window if len(history) >= limit else now
        return max(now, budget_due, self.rename_backoff_until.get(thread, now),
                   self.rename_circuit_until.get(thread, now))

    def _rename_blocked(self, thread):
        return self.clock() < self.rename_circuit_until.get(thread, 0)

    def rename_report(self):
        threads = {thread: {'due': self._rename_due(thread),
                            'blocked': self._rename_blocked(thread),
                            'failures': self.rename_failures[thread],
                            'generation': projection.event.generation,
                            'current_generation': self.generations.get(thread),
                            'status': projection.prefix.display if projection.prefix else None,
                            'kind': projection.event.kind,
                            'scheduled': thread in self.rename_jobs and not self.rename_jobs[thread].done()}
                   for thread, projection in self.rename_pending.items()}
        return {'pending_count': len(threads), 'clock': 'monotonic seconds', 'threads': threads}

    async def _rename(self, event, config, prefix, base=None, expected=None, valid=None, *, business_token=None):
        valid = valid or (lambda: self._valid(event, config))
        if not valid():
            return
        if not self.title_updates:
            if base:
                self.diagnostics['title_projection_disabled'] += 1
                self.diagnostics['title_projection_partial'] += 1
            return
        previous = self.rename_pending.get(event.thread)
        lineage = object() if base is not None else None
        if base is not None and business_token is None:
            business_token = getattr(self.peer, 'business_projection_token', lambda _: None)(event.thread)
        if previous:
            self.diagnostics['rename_coalesced'] += 1
            # A status-only update keeps the latest approved business proposal,
            # but never inherits a proposal from an invalid generation/config.
            if base is None and self._valid(previous.event, previous.config):
                base, expected = previous.base, previous.expected
                lineage = previous.business_lineage
                business_token = previous.business_token
        projection = Projection(event, config, prefix, base, expected, valid, lineage, business_token)
        self.rename_pending[event.thread] = projection
        await self._flush_rename(event.thread)

    async def _flush_rename(self, thread, *, deferred=False):
        if getattr(self.peer, 'awaiting_name', lambda _: False)(thread):
            # Telegram has no GET; a service-name observation will wake this
            # latest desired state. Do not poll an endpoint that doesn't exist.
            self.diagnostics['rename_name_unobserved'] += 1
            return
        async with self.write_locks[thread]:
            projection = self.rename_pending.get(thread)
            if projection is None:
                return
            # Assessment revision fences unapproved/in-flight immediate work.
            # Once deferred, this is approved desired state, not an old model
            # result: NO_CHANGE/new evidence must not erase it. Generation,
            # config and latest-projection identity still fence every write.
            valid = lambda: (self._valid(projection.event, projection.config)
                             and (deferred or projection.valid())
                             and self.rename_pending.get(thread) is projection)
            if not valid():
                self.rename_pending.pop(thread, None)
                return
            if self._rename_blocked(thread) or self._rename_due(thread) > self.clock():
                self._defer_rename(thread)
                return
            # Do not save a rendered title for ten minutes: use current status
            # and the latest approved business projection (or fresh remote base).
            display = self.current_status.get(thread)
            prefix = next((p for p in projection.config.prefixes if p.display == display), projection.prefix)
            if thread in self.rename_circuit_until:
                self.diagnostics['rename_probe'] += 1
            outcome = await self._write_title(projection.event, projection.config, prefix,
                                              projection.base, projection.expected, valid, projection)
            if outcome != 'deferred' and self.rename_pending.get(thread) is projection:
                self.rename_pending.pop(thread, None)

    def _defer_rename(self, thread):
        self.diagnostics['rename_deferred'] += 1
        if len(self.rename_history[thread]) >= self._rename_policy(thread)[1]:
            self.diagnostics['rename_budget_exhausted'] += 1
        if thread not in self.rename_jobs and not self.closed:
            self.rename_jobs[thread] = asyncio.create_task(self._deferred_rename(thread),
                                                         name='discord-thread-status-rename')
        self.wake.set()

    def _rename_failure(self, thread, error, base):
        self.diagnostics['rename_attempt_failed'] += 1
        self.rename_failures[thread] += 1
        failures = self.rename_failures[thread]
        delay = min(RENAME_WINDOW_SECONDS, RENAME_BACKOFF_MIN_SECONDS * 2 ** min(failures - 1, 10))
        try:
            retry_after = getattr(error, 'retry_after', 0)
            retry_after = retry_after.total_seconds() if isinstance(retry_after, timedelta) else float(retry_after)
        except (TypeError, ValueError, OverflowError):
            retry_after = 0
        if math.isfinite(retry_after):
            delay = max(delay, retry_after)
        if failures >= self.attempts:
            # A failed probe reopens the circuit, never a fresh immediate episode.
            self.rename_circuit_opens[thread] += 1
            cooldown = min(RENAME_CIRCUIT_MAX_SECONDS,
                           RENAME_WINDOW_SECONDS * 2 ** min(self.rename_circuit_opens[thread] - 1, 10))
            delay = max(delay, cooldown)
            self.rename_circuit_until[thread] = self.clock() + delay
            self.diagnostics['rename_circuit_open'] += 1
        self.rename_backoff_until[thread] = self.clock() + delay
        self.diagnostics['rename_backoff'] += 1
        if failures == self.attempts:
            self.diagnostics['rename_failed'] += 1
            self.diagnostics['rename_attempts_exhausted'] += 1
            if base:
                self.diagnostics['title_projection_partial'] += 1
        self._defer_rename(thread)

    def _rename_verified(self, thread, projection, name):
        successor = self.rename_pending.get(thread)
        if (projection.base and successor is not None and successor is not projection
                and successor.business_lineage is projection.business_lineage
                and successor.expected == projection.expected
                and successor.event.generation == projection.event.generation
                and successor.config.revision == projection.config.revision
                and self._valid(successor.event, successor.config)):
            # Only the exact inherited proposal may follow our verified write.
            # Independent proposals and human-name mismatches remain fail-closed.
            self.rename_pending[thread] = replace(successor, expected=name)
            self.diagnostics['rename_lineage_advanced'] += 1
        if thread in self.rename_circuit_until:
            self.diagnostics['rename_circuit_closed'] += 1
        self.rename_circuit_until.pop(thread, None)
        self.rename_circuit_opens.pop(thread, None)
        self.rename_failures.pop(thread, None)
        self.rename_backoff_until.pop(thread, None)

    async def _deferred_rename(self, thread):
        try:
            while thread in self.rename_pending and not self.closed:
                if getattr(self.peer, 'awaiting_name', lambda _: False)(thread):
                    return  # Cache eviction cannot turn deferred work into a busy spin.
                delay = self._rename_due(thread) - self.clock()
                if delay > 0:
                    # Never sleep while holding the write lock or any tail/consumer.
                    await self.sleep(delay)
                    continue
                self.idle.clear()
                self.rename_active.add(thread)
                try:
                    await self._flush_rename(thread, deferred=True)
                finally:
                    self.rename_active.discard(thread)
                    self.wake.set()
        finally:
            self.rename_jobs.pop(thread, None)
            self.wake.set()

    async def _close_renames(self):
        jobs = tuple(self.rename_jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self.rename_jobs.clear()
        self.rename_pending.clear()
        self.rename_active.clear()
