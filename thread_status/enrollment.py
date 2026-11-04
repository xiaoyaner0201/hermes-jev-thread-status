"""Loop-owned dynamic scope lifecycle; no enrollment authority in model text."""
import asyncio
from collections import Counter, OrderedDict
from .closure import Enrollment, permitted
from .operations import discord_id


class DynamicScopes:
    def _init_scopes(self):
        self.dynamic_scopes = OrderedDict()
        self.dynamic_limit = 1024
        self.enrollment_pins = Counter()
        self.generation_floor = 0

    def touch_scope(self, thread):
        if thread in self.dynamic_scopes:
            self.dynamic_scopes.move_to_end(thread)

    def _scope_idle(self, thread):
        if (self.enrollment_pins[thread] or self.write_locks[thread].locked()
                or any(thread in rows for rows in (self.pending, self.direct_jobs, self.direct_pending,
                    self.tail_jobs, self.tail_sessions, self.rename_pending, self.rename_jobs,
                    self.rename_active))
                or any(event.thread == thread for event, _, _ in self.promotions.values())
                or thread in self.store.candidates()):
            return False
        # Eviction must not reset a possibly dispatched PATCH's budget or cooldown.
        window, _ = self._rename_policy(thread)
        return (not any(t > self.clock() - window for t in self.rename_history.get(thread, ()))
                and self.rename_backoff_until.get(thread, 0) <= self.clock()
                and self.rename_circuit_until.get(thread, 0) <= self.clock())

    def _evict_scope(self, thread):
        self.generation_floor = max(self.generation_floor, self.generations[thread])
        for rows in (self.scopes, self.generations, self.write_locks, self.dynamic_scopes,
                     self.revisions, self.request, self.current_status, self.rename_history,
                     self.rename_failures, self.rename_backoff_until, self.rename_circuit_until,
                     self.rename_circuit_opens, self.enrollment_pins):
            rows.pop(thread, None)
        self.stopped.discard(thread)
        for rows in (self.seen, self.assessments, self.receipts_seen):
            for key in tuple(rows):
                if key[0] == thread:
                    rows.pop(key)
        for key in tuple(self.publisher_latest):
            if key[1] == thread:
                self.publisher_latest.pop(key)
        if self.closure:
            self.closure.scopes.pop(thread, None)
            self.closure.generations.pop(thread, None)
            self.closure.restored.discard(thread)
        self.store.forget_idle(thread)
        self.diagnostics['enroll_evicted'] += 1

    def enroll(self, scope):
        """Trusted runtime only, on the consumer loop; existing static scopes win."""
        if self.closed:
            return False
        if scope.thread in self.scopes:
            self.touch_scope(scope.thread)
            return self.scopes[scope.thread] == scope
        if len(self.dynamic_scopes) >= self.dynamic_limit:
            victim = next((t for t in self.dynamic_scopes if self._scope_idle(t)), None)
            if victim is None:
                self.diagnostics['enroll_capacity_busy'] += 1
                return False
            self._evict_scope(victim)
        self.generation_floor += 1
        self.scopes[scope.thread] = scope
        self.generations[scope.thread] = self.generation_floor
        self.write_locks[scope.thread] = asyncio.Lock()
        self.dynamic_scopes[scope.thread] = None
        if self.closure:
            self.closure.scopes[scope.thread] = scope
            self.closure.set_generation(scope.thread, self.generations[scope.thread])
        # Durable rows remain lazy: only a result/authorized business projection creates one.
        return True


class EnrollmentBridge:
    @property
    def scopes(self):
        # Snapshot for read-only hook threads; all mutations are loop-owned.
        return dict(self.consumer.scopes if self.consumer else self.operations.scopes)

    def _spawn_enrollment(self, fn, *args):
        if self.closed or self.saturated or not self.consumer:
            return
        if len(self.jobs) >= 128:
            self.diagnostics['enroll_queue_full'] += 1
            return
        async def run():
            try:
                await fn(*args)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.diagnostics['enroll_rejected_unverified'] += 1
        job = self.loop.create_task(run(), name='discord-thread-status-enrollment')
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)
        return job

    async def _ensure_enrolled(self, source):
        thread = source.get('thread_id')
        guild = source.get('scope_id') or source.get('guild_id')
        try:
            discord_id(thread)
            discord_id(guild)
            if source.get('chat_type') != 'thread':
                raise ValueError('not_thread_source')
        except ValueError:
            self.diagnostics['enroll_rejected_unverified'] += 1
            return None
        existing = self.consumer.scopes.get(thread)
        if existing:
            if existing.guild == guild:
                self.consumer.touch_scope(thread)
                return existing
            self.diagnostics['enroll_rejected_unverified'] += 1
            return None
        if thread in self.operations.exclude_threads:
            self.diagnostics['enroll_rejected_excluded'] += 1
            return None
        if not self.operations.enroll_parents:
            self.diagnostics['enroll_rejected_unverified'] += 1
            return None
        # Serializes first-GET + insertion; concurrent first events enroll exactly once.
        async with self.enrollment_lock:
            existing = self.consumer.scopes.get(thread)
            if existing:
                return existing if existing.guild == guild else None
            try:
                async with asyncio.timeout(10):
                    view = await self.consumer.peer.get_thread(thread)
                if view.parent not in self.operations.enroll_parents:
                    self.diagnostics['enroll_rejected_parent'] += 1
                    return None
                scope = Enrollment(thread, guild, view.parent, thread, 'task', True)
                if (type(view.kind) is not int or view.kind not in (11, 12)
                        or type(view.parent_kind) is not int or view.parent_kind not in (0, 5)
                        or not permitted(view, scope) or view.archived is not False
                        or self.closed or self.saturated):
                    raise ValueError('thread_unverified')
                before = set(self.consumer.dynamic_scopes)
                if not self.consumer.enroll(scope):
                    return None
                for evicted in before - self.consumer.dynamic_scopes.keys():
                    self._forget_scope(evicted)
                self.diagnostics['enroll_dynamic'] += 1
                return scope
            except Exception:
                self.diagnostics['enroll_rejected_unverified'] += 1
                return None

    def _forget_scope(self, thread):
        for rows in (self.sessions, self.session_ids):
            for key, value in tuple(rows.items()):
                if value == thread:
                    rows.pop(key, None)
        for rows in (self.turns,):
            for key, value in tuple(rows.items()):
                if value[0] == thread:
                    rows.pop(key, None)
        for rows in (self.admissions, self.activities, self.admission_turns):
            for key in tuple(rows):
                if key[0] == thread:
                    rows.pop(key, None)
        for rows in (self.openers, self.pending_bindings, self.bound_agents, self.metadata_paths):
            rows.pop(thread, None)

    def _command_source(self, key):
        # Pinned command producers omit source. Require their typed key AND the
        # latest SDK-cached human command in that thread, then GET its identity.
        # A key alone omits guild and cannot distinguish bot-authored commands.
        import discord
        if type(key) is not str or not self.native:
            return None
        parts = key.split(':')
        if (len(parts) not in (6, 7) or parts[0] != 'agent' or not parts[1]
                or parts[2:4] != ['discord', 'thread'] or parts[4] != parts[5]):
            return None
        from hermes_constants import get_hermes_home
        from hermes_cli.profiles import get_active_profile_name
        from gateway.session import profile_from_session_key_namespace
        if (get_hermes_home().resolve() != self.home.resolve()
                or profile_from_session_key_namespace(parts[1]) != get_active_profile_name()):
            return None
        try:
            thread = discord_id(parts[5])
            if len(parts) == 7:
                discord_id(parts[6])
        except ValueError:
            return None
        channel = self.native.get_channel(int(thread))
        if not isinstance(channel, discord.Thread):
            return None
        message = next((m for m in reversed(self.native.cached_messages)
                        if str(m.channel.id) == thread), None)
        if (message is None or message.author.bot is not False
                or not message.content.startswith('/')):
            return None
        return {'thread_id': thread, 'chat_type': 'thread', 'scope_id': str(channel.guild.id),
                'user_id': str(message.author.id), 'message_id': str(message.id),
                'command': message.content}

    def _enroll_control(self, key, command, reason, stop_attempt=False, quick_aliases=None):
        if len(self.jobs) >= 128:
            self.diagnostics['enroll_queue_full'] += 1
            return
        source = self._command_source(key)
        if not source:
            self.diagnostics['enroll_rejected_unverified'] += 1
            return
        expected = '/stop' if reason is not None else command
        from .command_provenance import matches_cached_command
        if not matches_cached_command(source.get('command', ''), expected, quick_aliases or {}):
            self.diagnostics['enroll_rejected_unverified'] += 1
            return
        token = object()
        thread = source['thread_id']
        self.admission_tokens[thread] = token
        self._spawn_enrollment(self._run_control, source, key, command, reason, token, stop_attempt)

    async def _run_control(self, source, key, command, reason, token, stop_attempt):
        thread = source['thread_id']
        self.consumer.enrollment_pins[thread] += 1
        try:
            await self._verify_control(source, key, command, reason, token, stop_attempt)
        finally:
            self.consumer.enrollment_pins[thread] -= 1
            if not self.consumer.enrollment_pins[thread]:
                self.consumer.enrollment_pins.pop(thread, None)
            if self.admission_tokens.get(thread) is token:
                self.admission_tokens.pop(thread, None)

    async def _verify_control(self, source, key, command, reason, token, stop_attempt):
        async with asyncio.timeout(10):
            observed = await self.consumer.peer.get_message(source['thread_id'], source['message_id'])
        if observed.get('bot') is not False or observed.get('author_id') != source['user_id']:
            self.diagnostics['enroll_rejected_unverified'] += 1
            return
        scope = await self._ensure_enrolled(source)
        if (not scope or self.closed or self.saturated
                or self.admission_tokens.get(scope.thread) is not token):
            return
        self.sessions[key] = scope.thread
        while len(self.sessions) > 256:
            self.sessions.popitem(last=False)
        if reason is not None:
            self._stopped(key, reason)
        else:
            # pre_command is emitted before the idle handler, not on live stop.
            # Only a confirmed effect is allowed to select /stop's status.
            self.consumer.stop(scope.thread, '' if stop_attempt else command)
            self._save_report()

    def _queue_context(self, route, callback, args):
        # Capture ordering on the owning loop, before even scheduling an await.
        thread = route[0]['THREAD_ID']
        admission = self.admitting.get(thread)
        token = self.admission_tokens.get(thread)
        if not admission:
            if token is not None:
                self.diagnostics['context_bootstrap_superseded'] += 1
                return
            token = object()
            self.admission_tokens[thread] = token
        job = self._spawn_enrollment(self._enroll_context, route, callback, args, admission, token)
        if not admission:
            # A second hook for this bootstrap may join it; a later real
            # admission replaces ownership without being cancelled by us.
            if job:
                self.admitting[thread] = job
            def finished(done):
                if self.admitting.get(thread) is done:
                    self.admitting.pop(thread, None)
                if self.admission_tokens.get(thread) is token:
                    self.admission_tokens.pop(thread, None)
            if job:
                job.add_done_callback(finished)
            else:
                finished(None)

    async def _enroll_context(self, route, callback, args, admission, token):
        data, _ = route
        # A cold human admission may already own this exact source. Do not race
        # its direct status with an output-only bootstrap that has no user body.
        if admission:
            await asyncio.shield(admission)
            if self.admissions.get((data['THREAD_ID'], data['MESSAGE_ID'])) != self.consumer.generations.get(data['THREAD_ID']):
                self.diagnostics['context_bootstrap_superseded'] += 1
                return
        source = {'thread_id': data['THREAD_ID'], 'chat_type': data['CHAT_TYPE'],
                  'scope_id': data['SCOPE_ID'], 'user_id': data.get('USER_ID')}
        # Verify the original human message too. An output body is never authority.
        if not admission:
            await self._admit(source, data['SESSION_KEY'], data['MESSAGE_ID'], '', None,
                              context_only=True, admission_token=token)
            if self.admission_tokens.get(data['THREAD_ID']) is not token:
                self.diagnostics['context_bootstrap_superseded'] += 1
                return
        # The captured event remains valid after its host callback context exits.
        # If the weak-bound agent is still live, it must not have moved to a new turn.
        agent = data['AGENT_REF']()
        if agent is not None and (getattr(agent, 'session_id', None) != args[0]
                or getattr(agent, '_current_turn_id', None) != args[1]
                or getattr(agent, '_gateway_session_key', None) != data['SESSION_KEY']):
            self.diagnostics['native_context_rejected'] += 1
            return
        if data['THREAD_ID'] in self.consumer.scopes:
            if callback != self._bind_context:
                self._bind_context(route, args[0], args[1])
            callback(route, *args)
