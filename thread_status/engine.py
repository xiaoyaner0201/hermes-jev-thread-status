"""One bounded loop-owned consumer. Hook threads only post bounded envelopes to it."""
import asyncio
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from hashlib import sha256
from .closure import permitted
from .jev import minimize
from .titles import render_title, strip_prefixes, leading_prefix
from .tail import TailAssessment
from .rename import RenameScheduler, RENAME_WRITE_TIMEOUT
from .enrollment import DynamicScopes
from .prefix_policy import removal_prefixes, removal_recognition


@dataclass(frozen=True)
class Event:
    thread: str
    kind: str
    id: str
    generation: int
    text: str
    phase: str = 'stage'
    command: str = ''
    receipt: object = None
    redacted: bool = False
    truncated: bool = False
    coalesced: bool = False
    session_id: str = ''
    turn_id: str = ''
    context: object = None
    defer_semantic: bool = False
    publisher_revision: int = 0


class Consumer(DynamicScopes, RenameScheduler, TailAssessment):
    def __init__(self, config, peer, jev, store, scopes, *, closure=None, title_updates=True,
                 coalesce=.04, attempts=3, on_update=None, titles=None, auxiliary=None,
                 clock=time.monotonic, sleep=asyncio.sleep):
        self.config, self.peer, self.jev, self.store, self.scopes = config, peer, jev, store, dict(scopes)
        self.closure, self.title_updates = closure, title_updates
        self.coalesce, self.attempts = coalesce, attempts
        self.generations = {t: 0 for t in scopes}
        self.stopped = set()
        self.pending = OrderedDict()
        self.seen = OrderedDict()
        self.assessments = OrderedDict()
        self.promotions = OrderedDict()
        self.receipts_seen = OrderedDict()
        self.publisher_latest = {}
        self.publisher_serial = 0
        self.request = {}
        self.current_status = {}
        self.diagnostics = Counter()
        self.wake = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()
        self.worker = None
        self.closed = False
        self.on_update = on_update
        self.titles = titles
        self.auxiliary = auxiliary or titles
        self.revisions = Counter()
        self.direct_jobs = {}
        self.direct_pending = {}
        self.tail_jobs = {}
        self.tail_sessions = {}
        self.write_locks = {thread: asyncio.Lock() for thread in scopes}
        self._init_renames(clock, sleep)
        self._init_scopes()

    def _cancel_fork(self, thread):
        session = self.tail_sessions.get(thread)
        if session:
            for target in {id(t): t for t in (self.titles, self.auxiliary)}.values():
                cancel = getattr(target, 'cancel', None)
                if callable(cancel):
                    cancel(session)

    async def start(self):
        if not self.worker:
            self.worker = asyncio.create_task(self._run(), name='discord-thread-status-consumer')

    def new_work(self, thread):
        if thread not in self.scopes:
            return -1
        generation = self.invalidate(thread, 'new_work')
        self.stopped.discard(thread)
        return generation

    def invalidate(self, thread, reason):
        if thread not in self.scopes:
            return -1
        self.generations[thread] += 1
        self.touch_scope(thread)
        self.pending.pop(thread, None)
        self.request.pop(thread, None)
        self.revisions[thread] += 1
        self._cancel_fork(thread)
        self.direct_pending.pop(thread, None)
        if self.closure:
            self.closure.invalidate(thread, reason)
            self.closure.set_generation(thread, self.generations[thread])
        self.wake.set()
        return self.generations[thread]

    def human_activity(self, thread):
        # SDK observation can cancel closure and old decisions, never authorize new_work.
        return self.invalidate(thread, 'human_activity')

    def stop(self, thread, command=''):
        generation = self.invalidate(thread, 'control')
        self.stopped.add(thread)
        self.submit(Event(thread, 'command', f'control:{generation}', generation, '', command=command))

    def thread_config(self, thread):
        return self.config.for_scope(self.scopes.get(thread))

    def title_prefixes(self):
        # Global recognition only: this union is never removal authority.
        return (*self.config.displays, *self.store.owned())

    def removal_prefixes(self, thread, parent=None):
        if parent is None:
            parent = getattr(self.scopes.get(thread), 'parent', None)
        return removal_prefixes(self.config, thread, parent, self.store.owned(),
                                self.store.thread_owned, self.store.legacy_owned)

    def retained_display(self, title, config):
        display = leading_prefix(title, self.title_prefixes())
        # Removal evidence never permits reapplying another group's status.
        # No-channel vocabularies retain their historical v0.2.1 behavior.
        if (self.config.channels_present or self.config.channels) and display not in (p.display for p in config.prefixes):
            return ''
        return display

    def configure(self, config):
        if config == self.config:
            return
        previous = {t: self.thread_config(t).revision for t in self.scopes}
        self.config = config
        if self.closure:
            self.closure.config = config
        for thread in self.scopes:
            if previous[thread] != self.thread_config(thread).revision:
                self.invalidate(thread, 'config_changed')
                self.current_status.pop(thread, None)
        # Existing host system sections are frozen. Integration requires session rebuild.
        self.diagnostics['prompt_requires_new_session'] += 1

    def _event_key(self, event):
        identity = event.id
        evidence = self._evidence(event)
        fingerprint = sha256(repr(evidence).encode()).hexdigest()
        if event.kind == 'assistant_message' and event.session_id and event.turn_id:
            identity = fingerprint
        elif event.receipt:
            identity = (event.receipt.publisher, event.receipt.message, fingerprint)
        if event.publisher_revision:
            identity = (identity, event.publisher_revision)
        return (event.thread, event.generation, self.thread_config(event.thread).revision, event.session_id,
                event.turn_id, event.kind, identity)

    def submit_verified(self, event):
        """Admit the latest GET-verified representation, not all historical bodies.

        The first representation keeps native lifecycle identity for receipt
        promotion. Substantive edits get a fresh token even on A -> B -> A;
        unchanged later observations retain it. No await separates ordering and
        admission, including when independent Publisher handles share a target.
        """
        if not self._valid(event, self.thread_config(event.thread)):
            return False
        receipt = event.receipt
        key = (receipt.publisher, event.thread, receipt.message)
        fingerprint = sha256(event.text.encode()).hexdigest()
        previous = self.publisher_latest.get(key)
        revision = 0
        if previous:
            timestamp, body, revision = previous
            if receipt.delivered_at < timestamp or (receipt.delivered_at == timestamp and fingerprint != body):
                self.diagnostics['publisher_stale_revision'] += 1
                return False
            if fingerprint != body:
                self.publisher_serial += 1
                revision = self.publisher_serial
        elif len(self.publisher_latest) >= 1024:
            self.diagnostics['publisher_revision_limit'] += 1
            return False
        self.publisher_latest[key] = (receipt.delivered_at, fingerprint, revision)
        return self.submit(replace(event, publisher_revision=revision))

    def submit(self, event):
        if self.closed or event.thread not in self.scopes or event.generation != self.generations[event.thread]:
            self.diagnostics['stale_or_unenrolled'] += 1
            return False
        if event.thread in self.stopped and event.kind != 'command':
            self.diagnostics['stopped_event'] += 1
            return False
        config = self.thread_config(event.thread)
        key = self._event_key(event)
        self.touch_scope(event.thread)
        if key in self.seen:
            self.diagnostics['duplicate'] += 1
            if event.receipt and event.phase == 'final' and key not in self.receipts_seen:
                if len(self.promotions) >= 128:
                    self.diagnostics['receipt_promotion_queue_full'] += 1
                    return False
                self.promotions[key] = (event, config, self.seen[key])
                self.receipts_seen[key] = True
                while len(self.receipts_seen) > 1024:
                    self.receipts_seen.popitem(last=False)
                self.idle.clear()
                self.wake.set()
                return True
            return False
        self.seen[key] = self.revisions[event.thread]
        if event.receipt and event.phase == 'final':
            self.receipts_seen[key] = True
            while len(self.receipts_seen) > 1024:
                self.receipts_seen.popitem(last=False)
        while len(self.seen) > 1024:
            self.seen.popitem(last=False)
        if len(self.pending) >= 128 and event.thread not in self.pending:
            self.diagnostics['queue_full'] += 1
            return False
        evidence = minimize(event.text)
        event = replace(event, text=evidence['text'], redacted=event.redacted or evidence['redacted'],
                        truncated=event.truncated or evidence['truncated'])
        direct = config.route(event.kind, event.command).direct
        if direct:
            self._set_status(event, direct)
            self.direct_pending[event.thread] = (event, config, direct)
            if event.thread not in self.direct_jobs:
                self.direct_jobs[event.thread] = asyncio.create_task(self._direct(event.thread),
                    name='discord-thread-status-direct')
        if event.kind == 'user_message':
            self.request[event.thread] = self._evidence(event)
        if not event.defer_semantic:
            slots = self.pending.setdefault(event.thread, OrderedDict())
            slot = 'final' if event.kind == 'assistant_message' and event.phase == 'final' else event.kind
            previous = slots.get(slot)
            if previous and slot == 'tool_message':
                combined = previous[0].text + '\n' + event.text
                event = replace(event, text=combined[-8000:], coalesced=True,
                                truncated=event.truncated or previous[0].truncated or len(combined) > 8000,
                                redacted=event.redacted or previous[0].redacted)
            slots[slot] = (event, config)
            slots.move_to_end(slot)
            self.revisions[event.thread] += 1
            self._cancel_fork(event.thread)
            if self.closure:
                self.closure.invalidate(event.thread, 'new_evidence')
                self.closure.set_generation(event.thread, event.generation)
        self.seen[key] = self.revisions[event.thread]
        self.idle.clear()
        self.wake.set()
        return True

    def _set_status(self, event, prefix):
        self.current_status[event.thread] = prefix.display
        self.diagnostics['status_selected_' + event.kind] += 1
        if self.closure and not prefix.auto_close:
            self.closure.invalidate(event.thread, 'status_not_closeable')
            self.closure.set_generation(event.thread, event.generation)

    async def _direct(self, thread):
        try:
            while thread in self.direct_pending and not self.closed:
                event, config, prefix = self.direct_pending.pop(thread)
                await self._rename(event, config, prefix, valid=lambda: self._valid(event, config)
                                   and self.current_status.get(thread) == prefix.display)
        finally:
            self.direct_jobs.pop(thread, None)

    def _valid(self, event, config):
        return (not self.closed and event.generation == self.generations.get(event.thread)
                and config.revision == self.thread_config(event.thread).revision
                and (event.thread not in self.stopped or event.kind == 'command'))

    @staticmethod
    def _evidence(event):
        data = minimize(event.text)
        data.update(redacted=event.redacted or data['redacted'], truncated=event.truncated or data['truncated'],
                    coalesced=event.coalesced)
        return data

    async def _write_title(self, event, config, prefix, base, expected, valid, projection):
        valid = valid or (lambda: self._valid(event, config))
        if not valid():
            return
        try:
            async with asyncio.timeout(RENAME_WRITE_TIMEOUT):
                view = await self.peer.get_thread(event.thread)
                if not permitted(view, self.scopes.get(event.thread)) or view.archived:
                    self.diagnostics['title_permission_or_scope'] += 1
                    if base:
                        self.diagnostics['title_projection_partial'] += 1
                    return
                if base and not getattr(self.peer, 'business_projection_valid', lambda *_: True)(
                        event.thread, projection.business_token):
                    if self.rename_pending.get(event.thread) is projection:
                        self.rename_pending[event.thread] = replace(projection, base=None, expected=None,
                                                                    business_lineage=None, business_token=None)
                    self._defer_rename(event.thread)
                    return 'deferred'  # Retry the prefix only; no await remains before dispatch below.
                prefixes = self.removal_prefixes(event.thread)
                recognized = removal_recognition(self.config, self.store.owned(),
                                                 self.store.thread_owned, self.store.legacy_owned)
                display = prefix.display if prefix else self.retained_display(view.name, config)
                render = getattr(self.peer, 'render_title', render_title)
                render_options = {'recognized': recognized} if recognized is not None else {}
                desired = render(base or view.name, display, prefixes, **render_options) if display else base
                if base and expected is not None and view.name not in (expected, desired):
                    self.diagnostics['projection_manual_rename'] += 1
                    self.diagnostics['title_projection_partial'] += 1
                    return
                if base and desired and strip_prefixes(desired, prefixes, recognized=recognized) != base:
                    self.diagnostics['projection_title_too_long'] += 1
                    self.diagnostics['title_projection_partial'] += 1
                    return
                if not valid():
                    return
                if desired is None or desired == view.name:
                    if base and desired == view.name:
                        self.store.project_business(event.thread, strip_prefixes(view.name, prefixes, recognized=recognized),
                                                    overwrite=True)
                        self.diagnostics['title_projection_verified'] += 1
                    self._rename_verified(event.thread, projection, view.name)
                    return
                if display and len(self.store.owned()) >= 1024 and display not in self.store.owned():
                    self.diagnostics['ownership_limit'] += 1
                    return
                # Recheck after GET as the clock/window can move while awaiting it.
                if self._rename_blocked(event.thread) or self._rename_due(event.thread) > self.clock():
                    self._defer_rename(event.thread)
                    return 'deferred'
                # Reserve before dispatch: cancellation/timeout cannot prove that
                # Discord did not apply the PATCH. Equality GET never refunds it.
                self.rename_history[event.thread].append(self.clock())
                await self.peer.rename(event.thread, desired)
                actual = await self.peer.get_thread(event.thread)
                if actual.name != desired:
                    raise ValueError('rename_not_verified')
                if display:
                    self.store.own(display, thread=event.thread)
                if base:
                    self.store.project_business(event.thread, strip_prefixes(actual.name, prefixes, recognized=recognized),
                                                overwrite=True)
                    self.diagnostics['title_projection_verified'] += 1
                self._rename_verified(event.thread, projection, actual.name)
                if not valid():
                    self.diagnostics['inflight_write_superseded'] += 1
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._rename_failure(event.thread, error, base)
            return 'deferred'

    async def _tail(self, thread):
        """One latest-batch assessment per target; never park the shared consumer."""
        try:
            while thread in self.pending and not self.closed:
                slots = self.pending.pop(thread)
                try:
                    await self._consume_batch(slots)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.diagnostics['consumer_failed'] += 1
                if self.coalesce and thread in self.pending:
                    await asyncio.sleep(self.coalesce)
        finally:
            self.tail_jobs.pop(thread, None)
            self.tail_sessions.pop(thread, None)
            self.wake.set()

    async def _run(self):
        try:
            while not self.closed:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=1)
                except TimeoutError:
                    pass
                self.wake.clear()
                if self.pending and self.coalesce:
                    await asyncio.sleep(self.coalesce)
                for thread in tuple(self.pending):
                    if thread not in self.tail_jobs and not self.closed:
                        self.tail_jobs[thread] = asyncio.create_task(self._tail(thread),
                            name='discord-thread-status-tail')
                for key, (event, config, revision) in tuple(self.promotions.items()):
                    cached = self.assessments.get(key)
                    # The target tail owns publication, including awaited title work.
                    # An exact final receipt can arrive before that tail even starts.
                    # Keep its original evidence revision, never attach it to a newer
                    # assessment or mark a merely pending assessment stale.
                    current = self._valid(event, config) and revision == self.revisions[event.thread]
                    if (not cached and current
                            and (event.thread in self.pending or event.thread in self.tail_jobs)):
                        continue
                    self.promotions.pop(key)
                    if cached and current and cached[0] == revision and cached[1].revision == config.revision:
                        _, _, decision, prefix = cached
                        if self.closure and prefix:
                            valid = lambda: self._valid(event, config) and cached[0] == self.revisions[event.thread]
                            scheduled = await self.closure.consider(prefix, decision, event.receipt, valid=valid)
                            self.diagnostics['closure_promoted' if scheduled else 'closure_blocked'] += 1
                    else:
                        self.diagnostics['receipt_semantics_stale'] += 1
                if self.direct_jobs:
                    await asyncio.gather(*tuple(self.direct_jobs.values()))
                if self.closure:
                    await self.closure.tick()
                if self.on_update:
                    self.on_update()
                if (not self.pending and not self.direct_jobs and not self.tail_jobs
                        and not self.promotions and not self.rename_active):
                    self.idle.set()
        finally:
            self.idle.set()

    async def drain(self):
        async with asyncio.timeout(30):
            await self.idle.wait()

    async def aclose(self):
        self.closed = True
        await self._close_renames()
        for thread in tuple(self.tail_sessions):
            self._cancel_fork(thread)
        for job in tuple(self.tail_jobs.values()):
            job.cancel()
        await asyncio.gather(*tuple(self.tail_jobs.values()), return_exceptions=True)
        for target in {id(t): t for t in (self.titles, self.auxiliary)}.values():
            close = getattr(target, 'aclose', None)
            if callable(close):
                await close()
        self.pending.clear()
        self.request.clear()
        self.seen.clear()
        self.assessments.clear()
        self.promotions.clear()
        self.receipts_seen.clear()
        self.publisher_latest.clear()
        self.direct_pending.clear()
        for job in tuple(self.direct_jobs.values()):
            job.cancel()
        await asyncio.gather(*tuple(self.direct_jobs.values()), return_exceptions=True)
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
        if self.jev:
            await self.jev.aclose()
