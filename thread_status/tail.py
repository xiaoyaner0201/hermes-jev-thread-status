"""One coalesced semantic assessment per latest evidence revision, never per event kind."""
import asyncio
from contextvars import Context
from dataclasses import replace
from .titles import strip_prefixes, validate_generated, render_title
from .native_titles import NativeRouteUnavailable
from .cache_fork import FORK_VALID
from .prefix_policy import removal_recognition

DISCORD_READ_TIMEOUT = 10


class TailAssessment:
    async def _read_title_thread(self, thread):
        try:
            async with asyncio.timeout(DISCORD_READ_TIMEOUT):
                return await self.peer.get_thread(thread)
        except TimeoutError:
            self.diagnostics['title_read_timeout'] += 1
            raise

    async def _consume_batch(self, slots):
        allowed_rows = [(event, config) for event, config in slots.values()
                        if event.kind == 'command' or config.enabled.get(event.kind, False)]
        if not allowed_rows:
            return
        allowed = [row[0] for row in allowed_rows]
        event, config = allowed_rows[-1]
        if not self._valid(event, config):
            return
        self.tail_sessions[event.thread] = event.session_id
        revision = self.revisions[event.thread]
        valid = lambda: self._valid(event, config) and self.revisions[event.thread] == revision
        business_token = getattr(self.peer, 'business_projection_token', lambda _: None)(event.thread)
        business_valid = lambda: getattr(self.peer, 'business_projection_valid', lambda *_: True)(
            event.thread, business_token)
        if isinstance(event.context, Context):
            context = event.context.copy()
            context.run(FORK_VALID.set, valid)
            event = replace(event, context=context)
        direct = self.direct_jobs.get(event.thread)
        if direct:
            await direct
        if not valid():
            return
        # Latest permitted stage chooses the status route, with ALL of that route's
        # candidates; earlier event kinds remain evidence, not separate assessments.
        semantic = [e for e in allowed if config.route(e.kind, e.command).candidates]
        candidates = config.route(semantic[-1].kind).candidates if semantic else ()
        if config.route(allowed[-1].kind, allowed[-1].command).direct:
            candidates = ()  # a later direct event cannot fall back into old tool classification
        prefix = None
        for e in allowed:
            route = config.route(e.kind, e.command)
            if route.direct:
                prefix = route.direct
        receipt = event.receipt if event.kind == 'assistant_message' and event.phase == 'final' else None
        snapshot = None
        title_requested = config.auto_title and self.titles is not None and bool(event.session_id)
        if title_requested:
            try:
                snapshot = self.titles.snapshot(event.session_id)
            except Exception:
                self.diagnostics['native_title_unavailable'] += 1
        title_requested = title_requested and snapshot is not None and event.kind != 'command'
        if not candidates and not title_requested and not (prefix and prefix.auto_close and receipt):
            return
        if self.jev is None:
            self.diagnostics['jev_unavailable'] += 1
            return
        expected = None
        business_owned = False
        try:
            if title_requested:
                expected = await self._read_title_thread(event.thread)
            base = (snapshot if isinstance(snapshot, str) else snapshot.title if snapshot else '') or ''
            if expected is not None:
                prefixes = self.removal_prefixes(event.thread)
                recognized = removal_recognition(self.config, self.store.owned(),
                                                 self.store.thread_owned, self.store.legacy_owned)
                base = strip_prefixes(expected.name, prefixes, recognized=recognized)
                # A fresh GET is not proof of automatic business-title ownership.
                # Only a matching trusted native snapshot may bootstrap ownership.
                # A prefix-only write is not evidence of business provenance.
                native_base = (snapshot if isinstance(snapshot, str) else snapshot.title) or ''
                projection_allowed = (business_valid() and
                    getattr(self.peer, 'business_projection_allowed', lambda _: True)(event.thread))
                if native_base and base == native_base and projection_allowed:
                    self.store.project_business(event.thread, native_base)
                business_owned = projection_allowed and self.store.business_matches(event.thread, base) is True
                if not business_owned:
                    self.diagnostics['projection_business_unowned'] += 1
            state = {'event': event.kind, 'phase': event.phase, 'scope': self.scopes[event.thread].kind,
                     'task_scope': self.scopes[event.thread].task,
                     'request': self.request.get(event.thread, {'missing': True}),
                     'visible_evidence': self._evidence(event),
                     'events': [{'event': e.kind, 'phase': e.phase, 'evidence': self._evidence(e)} for e in allowed],
                     'previous_status': self.current_status.get(event.thread),
                     'title_requested': bool(title_requested), 'base_title': base,
                     'title_projection_owned': business_owned,
                     'trusted_work_facts': 'Scoped owned-work checks required for closure; these outputs are not send receipts.'}
            async with asyncio.timeout(15):
                decision = await self.jev.decide(config, candidates, state)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.diagnostics['decision_failed'] += 1
            return
        if not valid():
            self.diagnostics['stale_decision'] += 1
            return
        business_owned = business_owned and business_valid()
        generated = None
        combined = False
        if decision.ambiguous:
            self.diagnostics['status_ambiguous'] += 1
            if self.auxiliary is not None and event.session_id:
                combined = True
                try:
                    choice, generated = await self.auxiliary.assess(event.session_id, state, event.context,
                        candidates, title_requested and business_owned and decision.rename)
                    if choice not in (*[f's{i}' for i in range(len(candidates))], 'NO_CHANGE'):
                        raise ValueError('invalid_auxiliary_choice')
                    decision = replace(decision, choice=choice, ambiguous=choice == 'NO_CHANGE')
                    self.diagnostics['ambiguity_check_completed'] += 1
                except asyncio.CancelledError:
                    raise
                except NativeRouteUnavailable:
                    self.diagnostics['native_bound_route_unavailable'] += 1
                    self.diagnostics['ambiguity_check_failed'] += 1
                except Exception:
                    self.diagnostics['ambiguity_check_failed'] += 1
            business_owned = business_owned and business_valid()
            if not valid():
                self.diagnostics['stale_decision'] += 1
                return
            if decision.ambiguous:
                self.diagnostics['status_unknown_kept'] += 1
        if candidates and decision.choice != 'NO_CHANGE':
            try:
                if not decision.choice.startswith('s') or not decision.choice[1:].isdigit():
                    raise ValueError('invalid_choice')
                prefix = candidates[int(decision.choice[1:])]
            except (ValueError, IndexError):
                self.diagnostics['invalid_choice'] += 1
                return
        elif candidates:
            self.diagnostics['no_change'] += 1
        proposal = None
        if title_requested and business_owned and decision.rename is True and (not combined or generated is not None):
            proposal = await self._generate_title(event, snapshot, state, expected, valid, config, prefix,
                                                  generated, business_valid)
            if not valid():
                return
            if proposal is False:  # Manual metadata changed: do not apply even the old status.
                return
        if not business_valid():
            proposal = None  # Revoke only the business proposal, not the status choice.
        if prefix:
            self._set_status(event, prefix)
        if prefix or proposal:
            await self._rename(event, config, prefix, proposal or None,
                               expected.name if proposal else None, valid, business_token=business_token)
        if self.closure and prefix and receipt and valid():
            scheduled = await self.closure.consider(prefix, decision, receipt, valid=valid)
            self.diagnostics['closure_scheduled' if scheduled else 'closure_blocked'] += 1
        if valid():
            if event.kind == 'assistant_message':
                self.assessments[self._event_key(event)] = (revision, config, decision, prefix)
            while len(self.assessments) > 1024:
                self.assessments.popitem(last=False)

    async def _generate_title(self, event, snapshot, state, expected, valid, config, prefix, generated=None,
                              business_valid=lambda: True):
        try:
            proposal = generated if generated is not None else await self.titles.generate(event.session_id, snapshot, state, event.context)
            if not business_valid():
                return None
            prefixes = self.removal_prefixes(event.thread)
            recognized = removal_recognition(self.config, self.store.owned(),
                                             self.store.thread_owned, self.store.legacy_owned)
            base = (snapshot if isinstance(snapshot, str) else snapshot.title) or ''
            validate_generated(proposal, (base, strip_prefixes(expected.name, prefixes, recognized=recognized)), self.title_prefixes())
            display = prefix.display if prefix else self.retained_display(expected.name, config)
            if display and strip_prefixes(render_title(proposal, display, prefixes, recognized=recognized) or '',
                                          prefixes, recognized=recognized) != proposal:
                raise ValueError('generated_title_does_not_fit_projection')
            if not valid():
                self.diagnostics['stale_title'] += 1
                return None
            actual = await self._read_title_thread(event.thread)
            if not business_valid():
                return None
            if (actual.name != expected.name or self.titles.snapshot(event.session_id) != snapshot):
                self.diagnostics['manual_or_native_title_changed'] += 1
                return False
            if not valid():
                return None
            if not business_valid():
                return None
            if not self.titles.commit(event.session_id, snapshot, proposal):
                if self.titles.snapshot(event.session_id) != snapshot:
                    self.diagnostics['manual_or_native_title_changed'] += 1
                    return False
                self.diagnostics['native_title_write_blocked'] += 1
                self.diagnostics['title_projection_partial'] += 1
            else:
                self.diagnostics['native_title_verified'] += 1
            return proposal
        except asyncio.CancelledError:
            raise
        except NativeRouteUnavailable:
            self.diagnostics['native_bound_route_unavailable'] += 1
            self.diagnostics['title_generation_failed'] += 1
            return None
        except TimeoutError:
            return False  # Unknown Discord baseline: fail this assessment closed.
        except Exception:
            self.diagnostics['title_generation_failed'] += 1
            return None
