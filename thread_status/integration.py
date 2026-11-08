"""Host hooks + native SDK observers, fail-open and no adapter monkeypatching."""
import asyncio
from collections import Counter, OrderedDict
import json
import logging
from pathlib import Path
import threading
from .config import load, parse
from .operations import parse_operations
from .store import Store
from .closure import Closure, WorkFacts
from .discord_peer import DiscordPeer
from .engine import Consumer, Event
from .jev import JevClient, minimize
from .normalize import normalize_request
from .publisher import Publisher
from .context_hooks import ContextHooks
from .enrollment import EnrollmentBridge
from .context_normalize import ContextNormalization
from .prefix_policy import removal_prefixes, removal_recognition
from .recovery import ReloadRecovery

logger = logging.getLogger(__name__)

HOOKS = ('post_gateway_admission', 'post_tool_call', 'post_llm_call', 'on_interim_message',
         'agent_loop_stopped', 'pre_command', 'on_session_reset', 'pre_llm_call')
GAPS = {
    'busy_admission': 'run_inbound.py::_hm_handle_running_session_message and base adapter queues bypass post_gateway_admission; SDK cancels only',
    'turn_route': 'cold and reused gateway turns bind raw source + context-bound actual agent session/turn/task/key; kickoff-only loop-scoped ticket uses an opaque claim after native turn binding and verified enrollment. Busy kickoff origins are held without dispatch; a concurrent arrival during host authorization may still make outcome indeterminate and is held without retry',
    'session_retitle': 'SessionDB.set_auto_title supports only untitled/derived -> llm once; repeated automatic semantic retitle requires provenance-safe expected-title CAS; user setter is NOT used',
    'general_automatic_titles': 'CLI/TUI and non-Discord automatic hooks NOT connected; NativeTitles helper alone is not general automatic integration',
    'title_route': 'Pinned host-internal cache-parity fork of exact weak-bound live parent; no PluginLlm/oneshot/routed fallback. Custom TLS/extra_headers are still re-read by bound base_url; upgrade ABI must be reverified',
    'assistant_delivery': 'turn_finalizer._apply_output_hooks runs before gateway send; stream_delivery interim is not a delivery receipt; native bot messages have no trusted phase/turn',
    'pending_stop': 'run_agent_cache._interrupt_and_clear_session omits agent_loop_stopped for pending sentinel',
    'command_effect': 'confirmed stop_command/stop_command_handler selects canonical bare /stop; argument-qualified precedence unknown; pending/background-only/noop are not confirmed effects',
    'background_work': 'native scoped gateway/process/delegate/interaction facts exist, but connector is NOT installed; scoped facts callback may be supplied by owned publisher; unknown owned external work blocks closure',
    'cache_key': 'opt-in normalize_context strips verified scoped thread prefixes before gateway pin/signature; cache misses/display aliases fail open. Explicit keys preserved; no generated-key repair or cache-hit guarantee',
    'external_publishers': 'Publisher.delivered API implemented; cron/n8n consumers and existing title writers NOT connected',
    'old_writer': 'no production writer handover performed; exclusive_archive_writer defaults false',
}


class Runtime(ReloadRecovery, EnrollmentBridge, ContextHooks, ContextNormalization):
    work_facts = WorkFacts  # Use this constructor across native directory-plugin namespaces.

    def __init__(self, config, operations, data_dir):
        self.config, self.operations, self.data_dir = config, operations, Path(data_dir)
        self.home = self.data_dir.parent.parent
        self.llm = None
        self.session_db = None
        self.loop = None
        self.consumer = None
        self.store = None
        self.native = None
        self.listeners = []
        self.boot_task = None
        self.close_task = None
        self.sessions = OrderedDict()
        self.session_ids = OrderedDict()
        self.bound_agents = {}
        self.turns = OrderedDict()
        self.admissions = OrderedDict()
        self.activities = OrderedDict()
        self.openers = {}
        self.pending_bindings = {}
        self.admission_turns = OrderedDict()
        self.mailbox = threading.BoundedSemaphore(256)
        self.closed = False
        self.saturated = False
        self.diagnostics = Counter()
        from .native_titles import NativeTitles
        self.title_service = NativeTitles(None, None, self.home)
        if not self.title_service.available:
            self.diagnostics['native_fork_host_abi_unavailable'] += 1
        self.facts_provider = lambda _: None
        self.jobs = set()
        self.owned_prefixes = ()
        self.thread_owned_prefixes = {}
        self.legacy_owned_prefixes = ()
        self.metadata_paths = {}
        self.enrollment_lock = asyncio.Lock()
        self.admitting = {}
        self.admission_tokens = {}
        self._init_recovery()

    @property
    def vocabulary(self):
        return self.consumer.config if self.consumer else self.config

    def thread_config(self, thread):
        return self.vocabulary.for_scope(self.scopes.get(thread))

    def removal_prefixes(self, thread, parent=None):
        if parent is None:
            parent = getattr(self.scopes.get(thread), 'parent', None)
        return removal_prefixes(self.vocabulary, thread, parent, self.owned_prefixes,
                                self.thread_owned_prefixes, self.legacy_owned_prefixes)

    def reconfigure(self, config):
        """Owning loop only. Frozen session sections still require re-registration."""
        if len(config.discord_prompt) > 4000:
            raise ValueError('Frozen host prompt-section budget is 4000 characters; vocabulary exceeds it')
        self.config = config
        if self.consumer:
            self.consumer.configure(config)
        telegram = getattr(self, 'telegram', None)
        if telegram:
            from dataclasses import replace
            telegram.reconfigure(replace(config, channels=(), channels_present=False))

    def report(self):
        return {'enabled': self.operations.enabled,
                'connected': bool(self.native and self.native.is_ready() and self.consumer and not self.closed),
                'config_revision': self.vocabulary.revision, 'enrolled_threads': len(self.scopes),
                'rule_sets': self.vocabulary.rule_sets(),
                'dynamic_threads': len(self.consumer.dynamic_scopes) if self.consumer else 0,
                'diagnostics': dict(self.diagnostics + (self.consumer.diagnostics if self.consumer else Counter())),
                'renames': self.consumer.rename_report() if self.consumer else {'pending_count': 0, 'threads': {}},
                'capability_gaps': GAPS, 'native_auto_archive': 'disabled: native final-delivery result unobservable; scoped work connector not installed',
                'archive_writer': 'explicit handover asserted' if self.operations.exclusive_archive_writer else 'disabled: no handover',
                'candidates': self.store.candidates() if self.store else {}}

    def _save_report(self):
        if not self.store:
            return
        self.owned_prefixes = self.store.owned()
        self.thread_owned_prefixes = self.store.thread_owned
        self.legacy_owned_prefixes = self.store.legacy_owned
        self._refresh_metadata_paths()
        target = self.data_dir / 'status.json'
        temporary = target.with_suffix('.tmp')
        try:
            temporary.write_text(json.dumps(self.report(), ensure_ascii=False, sort_keys=True))
            temporary.replace(target)
        except OSError:
            self.diagnostics['status_snapshot_failed'] += 1

    def post(self, fn, *args):
        if self.closed or not self.loop or not self.consumer:
            return
        if not self.mailbox.acquire(blocking=False):
            # Stop external writes on overflow; never drop invalidations and keep writing.
            self.saturated = True
            self.consumer.closed = True
            self.consumer.closure.enabled = False
            self.diagnostics['mailbox_overflow_disabled'] += 1
            return
        def run():
            try:
                if not self.closed and not self.saturated:
                    fn(*args)
            except Exception:
                self.diagnostics['bridge_failed'] += 1
            finally:
                self.mailbox.release()
        try:
            self.loop.call_soon_threadsafe(run)
        except RuntimeError:
            self.mailbox.release()

    def factory(self, native, adapter):
        if self.closed or not self.operations.enabled:
            return
        if self.native is native:
            return
        if self.native is not None and self.native is not native:
            if not self._rebind_closed_native(native):
                self.diagnostics['multiple_adapters_refused'] += 1
            return
        self.native = native
        self.loop = asyncio.get_running_loop()
        if self.boot_task is None:
            self.boot_task = self.loop.create_task(self._boot(), name='discord-thread-status-startup')
        # Read-only adapter deliberately unused. SDK listeners neither replace nor stop core handlers.
        self._add_native_listeners(native)

    def _rebind_closed_native(self, native):
        """Follow the adapter onto its rebuilt client after a reconnect.

        The Discord adapter closes its client and builds a new one on every reconnect, then calls
        this factory again. Only a closed previous client is replaced, on the same running loop;
        two live clients are still refused, so this never attaches to a second bot."""
        old = self.native
        closed = getattr(old, 'is_closed', None)
        try:
            if not callable(closed) or closed() is not True:
                return False
        except Exception:
            return False
        if asyncio.get_running_loop() is not self.loop:
            self.diagnostics['native_rebind_loop_mismatch'] += 1
            return False
        for event, callback in self.listeners:
            try:
                old.remove_listener(callback, event)
            except Exception:
                pass
        self.listeners.clear()
        self.native = native
        peer = getattr(self.consumer, 'peer', None)
        if peer is not None and getattr(peer, 'native', None) is old:
            peer.native = native
        self._add_native_listeners(native)
        self.diagnostics['native_rebound'] += 1
        self._save_report()
        return True

    def _add_native_listeners(self, native):
        for event, callback in (('on_message', self.on_message), ('on_message_edit', self.on_message_edit),
                                ('on_interaction', self.on_interaction),
                                ('on_disconnect', self.on_disconnect), ('on_ready', self.on_ready)):
            native.add_listener(callback, event)
            self.listeners.append((event, callback))

    async def _boot(self):
        jev = None
        try:
            deadline = asyncio.get_running_loop().time() + self.writer_timeout
            while not self.closed and self.operations.enabled:
                try:
                    # Acquire the real lease here; never probe/release/reacquire.
                    self.store = Store(self.data_dir / 'state.db')
                    break
                except ValueError as exc:
                    if str(exc) != 'state_writer_conflict':
                        raise
                    self._recovery_diagnostic('writer_wait')
                    if asyncio.get_running_loop().time() >= deadline:
                        self._recovery_diagnostic('writer_timeout')
                        raise
                    await asyncio.sleep(self.writer_interval)
            if self.closed or not self.operations.enabled:
                raise asyncio.CancelledError
            peer = self.make_peer()
            if self.operations.jev_enabled:
                # Off-loop: hydrating a profile's external secret sources may block; contextvars copy over.
                token = await asyncio.to_thread(self._profile_secret, 'TYPESAFE_API_KEY')
                if token:
                    jev = JevClient(token)
                else:
                    self.diagnostics['missing_typesafe_api_key'] += 1
            if self.closed or not self.operations.enabled:
                raise asyncio.CancelledError
            closure = Closure(self.store, peer, self.initial_scopes(), self.config,
                              lambda scope: self.facts_provider(scope), enabled=self.operations.archive_enabled,
                              exclusive_writer=self.operations.exclusive_archive_writer)
            self.consumer = Consumer(self.config, peer, jev, self.store, self.initial_scopes(),
                                     closure=closure, title_updates=self.operations.title_updates,
                                     on_update=self._save_report)
            from hermes_state import SessionDB
            self.session_db = SessionDB(self.home / 'state.db')
            if self.title_service.available:
                self.title_service.db = self.session_db
                self.consumer.auxiliary = self.title_service
                # The tail gates title work with the thread's effective auto_title.
                self.consumer.titles = self.consumer.auxiliary
            await self.consumer.start()
            self._save_report()
        except BaseException as exc:
            if isinstance(exc, Exception):
                self.diagnostics['startup_failed'] += 1
            # Class name only: host exceptions may carry request or credential detail.
            logger.warning('discord-thread-status startup failed (%s); status titles stay off until reload/restart',
                           type(exc).__name__)
            if self.consumer:
                await self.consumer.aclose()
                self.consumer = None
            elif jev:
                await jev.aclose()
            if self.session_db:
                self.session_db.close()
                self.session_db = None
            if self.store:
                self.store.close()
                self.store = None
            for event, callback in self.listeners:
                self.native.remove_listener(callback, event)
            self.listeners.clear()
            if not isinstance(exc, Exception):
                raise

    def _profile_secret(self, name):
        """Read a credential for THIS plugin's own profile home.

        The platform factory runs in the adapter connect task, outside any turn scope. Under
        ``multiplex_profiles`` the host fails closed on unscoped reads, and an ambient scope (if
        any) may belong to a different profile, so never trust it: bind this runtime's own home
        for the read only. Launch home: the host's launch secret mapping (keeps env-injected
        values). Other homes: that profile's own files only. Secret-only binding: no terminal
        policy or other runtime scope is installed, so nothing else is built or logged.
        Single-profile hosts keep the plain host read."""
        from agent.secret_scope import (UnscopedSecretError, build_profile_secret_scope, get_secret,
                                        is_multiplex_active, reset_secret_scope, set_secret_scope)
        if not is_multiplex_active():
            try:
                return get_secret(name)
            except UnscopedSecretError:
                pass  # multiplex activated between the check and the read: use the own-home binding below
        from hermes_constants import (get_routing_process_hermes_home, hermes_home_key,
                                      reset_hermes_home_override, set_hermes_home_override)
        home = str(self.home)
        home_token = set_hermes_home_override(home)
        secret_token = None
        try:
            if hermes_home_key(home) == hermes_home_key(get_routing_process_hermes_home()):
                from tui_gateway.launch_profile_policy import launch_secret_scope
                mapping = launch_secret_scope(home)
            else:
                mapping = build_profile_secret_scope(Path(home))
            secret_token = set_secret_scope(mapping, profile_home=home)
            return get_secret(name)
        finally:
            if secret_token is not None:
                reset_secret_scope(secret_token)
            reset_hermes_home_override(home_token)

    async def on_ready(self):
        self._refresh_metadata_paths()
        if self.consumer and self.consumer.worker is None and not self.closed:
            await self.consumer.start()

    def make_peer(self):
        return DiscordPeer(self.native)

    def initial_scopes(self):
        return self.operations.scopes

    def _refresh_metadata_paths(self):
        from .discord_peer import metadata_path
        for thread in self.scopes:
            channel = self.native.get_channel(int(thread)) if self.native else None
            if channel is not None and hasattr(channel, 'parent'):
                self.metadata_paths[thread] = metadata_path(channel)

    async def on_disconnect(self):
        # A disconnect invalidates in-flight evidence; reconnect never resumes old close authority.
        if self.consumer:
            for thread in self.scopes:
                self.consumer.invalidate(thread, 'discord_disconnected')
            self._save_report()

    async def on_message(self, message):
        if self.closed or not self.consumer:
            return
        thread = str(getattr(getattr(message, 'channel', None), 'id', ''))
        if thread not in self.scopes:
            return
        if getattr(getattr(message, 'author', None), 'bot', None) is False:
            if (thread, str(getattr(message, 'id', ''))) in self.admissions:
                return
            self._observe_human(thread, str(getattr(message, 'id', '')))
            self._save_report()
        # Arbitrary bot messages are not authorized visible assistant stage/final receipts.

    async def on_message_edit(self, before, after):
        thread = str(getattr(getattr(after, 'channel', None), 'id', ''))
        if self.consumer and thread in self.scopes and getattr(after.author, 'bot', None) is False:
            self.consumer.human_activity(thread)

    async def on_interaction(self, interaction):
        thread = str(getattr(interaction, 'channel_id', ''))
        if self.consumer and thread in self.scopes and getattr(getattr(interaction, 'user', None), 'bot', None) is False:
            self.consumer.human_activity(thread)

    async def _admit(self, source, session_key, message_id, text, expected_generation, *, context_only=False,
                     admission_token=None):
        thread = str(source.get('thread_id') or '')
        scope = self.scopes.get(thread)
        if not self.consumer:
            return
        if scope is None:
            from .operations import discord_id
            try:
                for value in (source.get('thread_id'), source.get('scope_id') or source.get('guild_id'),
                              source.get('user_id'), message_id):
                    discord_id(value)
            except ValueError:
                self.diagnostics['enroll_rejected_unverified'] += 1
                return
        if source.get('chat_type') != 'thread' or (scope and str(source.get('scope_id') or source.get('guild_id') or '') != scope.guild):
            self.diagnostics['enroll_rejected_unverified'] += 1
            return
        self.consumer.enrollment_pins[thread] += 1
        try:
            await self._verify_admission(source, session_key, message_id, text, expected_generation,
                                         context_only=context_only, admission_token=admission_token)
        finally:
            self.consumer.enrollment_pins[thread] -= 1
            if not self.consumer.enrollment_pins[thread]:
                self.consumer.enrollment_pins.pop(thread, None)

    async def _verify_admission(self, source, session_key, message_id, text, expected_generation, *, context_only,
                                admission_token):
        thread = str(source.get('thread_id') or '')
        try:
            async with asyncio.timeout(10):
                observed = await self.consumer.peer.get_message(thread, message_id)
            if observed.get('bot') is not False or observed.get('author_id') != str(source.get('user_id')):
                self.diagnostics['nonhuman_admission_ignored'] += 1
                self.diagnostics['enroll_rejected_unverified'] += 1
                return
        except Exception:
            self.diagnostics['admission_identity_unproven'] += 1
            self.diagnostics['enroll_rejected_unverified'] += 1
            return
        if self.closed or self.saturated:
            return
        if admission_token is not None and self.admission_tokens.get(thread) is not admission_token:
            return
        if expected_generation is None:
            scope = await self._ensure_enrolled(source)
            if scope is None or thread in self.consumer.stopped:
                return
            if admission_token is not None and self.admission_tokens.get(thread) is not admission_token:
                return
            if (thread, message_id) in self.admissions:
                return
            expected_generation = self._observe_human(thread, message_id)
        if self.closed or self.saturated or self.consumer.generations.get(thread) != expected_generation:
            return
        dedup = (thread, message_id)
        if dedup in self.admissions:
            return
        self.admissions[dedup] = expected_generation
        while len(self.admissions) > 1024:
            self.admissions.popitem(last=False)
        self.sessions[session_key] = thread
        while len(self.sessions) > 256:
            self.sessions.popitem(last=False)
        gen = expected_generation
        self.consumer.stopped.discard(thread)
        self.diagnostics['cold_human_admission'] += 1
        # Even a synthetic malformed admission cannot turn a control command into normal user work.
        if not context_only and not text.lstrip().startswith('/'):
            evidence = minimize(text)
            event = Event(thread, 'user_message', message_id, gen, evidence['text'], defer_semantic=True,
                          redacted=evidence['redacted'], truncated=evidence['truncated'])
            self.openers[thread] = event
            self.consumer.submit(event)
            pending = self.pending_bindings.pop(thread, None)
            if pending:
                self._bind_context(*pending)
        self._save_report()

    def admitted(self, *, platform='', source=None, session_key='', message_id='', text='', **kwargs):
        if platform != 'discord' or type(source) is not dict:
            return None
        self.request_recovery()
        bounded_source = {k: source.get(k) for k in ('thread_id', 'chat_type', 'scope_id', 'guild_id', 'user_id')}
        # Scheduling coroutine creation on the owning loop avoids unbounded host callback tasks.
        self.post(self._enqueue_admission, bounded_source, session_key, str(message_id), text[:8000])
        return None

    async def _admit_kickoff(self, route, session_id, turn_id):
        ticket = route[0]['KICKOFF']
        try:
            await self._admit_kickoff_inner(route, session_id, turn_id)
        finally:
            ticket.ready.set()

    async def _admit_kickoff_inner(self, route, session_id, turn_id):
        """Commit only after the gateway dispatch actually returned success."""
        from .engine import Event
        from .jev import minimize
        data, _ = route
        ticket = data['KICKOFF']
        try:
            await asyncio.wait_for(ticket.done.wait(), 15)
        except asyncio.TimeoutError:
            ticket.failed = True
            return
        if (ticket.failed or not ticket.dispatched or ticket.runtime_ref() is not self
                or self.closed or self.saturated or not self.consumer):
            return
        agent = data['AGENT_REF']()
        if (agent is None or getattr(agent, 'session_id', None) != session_id
                or getattr(agent, '_current_turn_id', None) != turn_id
                or getattr(agent, '_gateway_session_key', None) != ticket.key):
            return
        source = {'thread_id': ticket.thread, 'chat_type': 'thread',
                  'scope_id': ticket.guild, 'user_id': ticket.user}
        scope = await self._ensure_enrolled(source)
        if (not scope or (ticket.parent and scope.parent != ticket.parent)
                or ticket.guild != scope.guild or self.closed or self.saturated
                or data['AGENT_REF']() is not agent
                or getattr(agent, 'session_id', None) != session_id
                or getattr(agent, '_current_turn_id', None) != turn_id
                or getattr(agent, '_gateway_session_key', None) != ticket.key):
            return
        # A real human turn or stop invalidates this in-flight synthetic opener.
        if (ticket.thread in self.consumer.stopped
                or self.admitting.get(ticket.thread) is not None
                or self.admission_tokens.get(ticket.thread) is not None
                or (ticket.baseline is not None and
                    self.consumer.generations.get(ticket.thread) != ticket.baseline)
                or (ticket.baseline is None and
                    any(key[0] == ticket.thread for key in self.admissions))):
            return
        generation = self._observe_human(ticket.thread, ticket.claim)
        evidence = minimize(ticket.content)
        event = Event(ticket.thread, 'user_message', ticket.claim, generation,
                      evidence['text'], defer_semantic=True, redacted=evidence['redacted'],
                      truncated=evidence['truncated'])
        self.openers[ticket.thread] = event
        if not self.consumer.submit(event):
            self.openers.pop(ticket.thread, None)
            return
        self.admissions[(ticket.thread, ticket.claim)] = generation
        self.sessions[ticket.key] = ticket.thread
        while len(self.admissions) > 1024:
            self.admissions.popitem(last=False)
        while len(self.sessions) > 256:
            self.sessions.popitem(last=False)
        ticket.admitted = True
        self.diagnostics['trusted_kickoff_admission'] += 1
        self._bind_context(route, session_id, turn_id)
        self._save_report()

    def _enqueue_admission(self, source, session_key, message_id, text):
        # A single tracked bounded admission job per thread; fresh input invalidates old state now.
        thread = str(source.get('thread_id') or '')
        if thread not in self.scopes and not self.operations.enroll_parents:
            self.diagnostics['enroll_rejected_unverified'] += 1
            return
        if (thread, message_id) in self.admissions:
            return
        if thread in self.scopes:
            self.sessions[session_key] = thread
            while len(self.sessions) > 256:
                self.sessions.popitem(last=False)
        expected_generation = self._observe_human(thread, message_id) if thread in self.scopes else None
        if len(self.jobs) >= 128:
            self.saturated = True
            self.consumer.closed = True
            self.consumer.closure.enabled = False
            self.diagnostics['admission_queue_overflow_disabled'] += 1
            return
        token = object()
        self.admission_tokens[thread] = token
        job = self.loop.create_task(self._admit(source, session_key, message_id, text, expected_generation,
                                              admission_token=token), name='discord-thread-status-admission')
        self.jobs.add(job)
        self.admitting[thread] = job
        def finished(done):
            if self.admitting.get(thread) is done:
                self.admitting.pop(thread, None)
            if self.admission_tokens.get(thread) is token:
                self.admission_tokens.pop(thread, None)
        job.add_done_callback(finished)
        job.add_done_callback(self.jobs.discard)

    def _observe_human(self, thread, message_id):
        key = (thread, message_id)
        if message_id and key in self.activities:
            return self.activities[key]
        generation = self.consumer.human_activity(thread)
        if message_id:
            self.activities[key] = generation
            while len(self.activities) > 1024:
                self.activities.popitem(last=False)
        return generation


    def stopped(self, *, platform='', session_key='', invalidation_reason='', **kwargs):
        if platform == 'discord':
            self.post(self._stopped, session_key, invalidation_reason)

    def _stopped(self, key, reason):
        thread = self.sessions.get(key)
        if not thread or thread not in self.scopes:
            self.diagnostics['stop_target_unknown'] += 1
            if reason in ('stop_command', 'stop_command_handler') and self.operations.enroll_parents:
                self._enroll_control(key, '', reason)
            return
        command = ''
        if reason in ('stop_command', 'stop_command_handler'):
            command, unknown = self.thread_config(thread).canonical_command('/stop')
            self.diagnostics['argument_match_unknown' if unknown else 'canonical_stop_confirmed'] += 1
        self.consumer.stop(thread, command)
        self._save_report()

    def command(self, *, platform='', session_key='', command='', alias_used='', args_raw='', surface='', **kwargs):
        if platform == 'discord':
            args_raw = args_raw if type(args_raw) is str else ''
            provenance_error = False
            try:
                from .command_provenance import observed_quick_aliases
                quick_aliases = (observed_quick_aliases(session_key, command, alias_used or command, args_raw)
                                 if surface == 'gateway' else {})
            except Exception:
                # Alias authority is optional; ordinary invalidation is not.
                quick_aliases = {}
                provenance_error = True
            stop_attempt = command == 'stop'
            command = alias_used or command
            canonical = (command if command.startswith('/') else '/' + command) if type(command) is str else ''
            self.post(self._command, session_key, canonical, args_raw, surface, stop_attempt, quick_aliases,
                      provenance_error)

    def _command(self, key, command='', args_raw='', surface='', stop_attempt=False, quick_aliases=None,
                 provenance_error=False):
        if provenance_error:
            # Fixed-cardinality diagnostic, updated only on the owning loop.
            self.diagnostics['quick_alias_provenance_error'] += 1
        thread = self.sessions.get(key)
        # pre_command has argument provenance even when its argument string is empty.
        # Only effect labels use canonical_command's conservative unknown-args rule.
        args = args_raw.strip()
        literal = command + (' ' + args if args else '') if command else ''
        if thread and thread in self.scopes:
            # Configured command status is not a successful effect or delivery receipt.
            self.consumer.stop(thread, literal if surface == 'gateway' and not stop_attempt else '')
        else:
            self.diagnostics['command_target_unknown'] += 1
            configs = (self.vocabulary, *(r.config for r in self.vocabulary.channels))
            # Parent is unknown here: preflight only, then verify/enroll and route on its own set.
            if surface == 'gateway' and (stop_attempt or any(c.route('command', literal).direct for c in configs)):
                self._enroll_control(key, literal, None, stop_attempt, quick_aliases)

    def reset(self, *, platform='', old_session_id='', new_session_id='', session_id='', **kwargs):
        if platform == 'discord':
            self.post(self._reset, old_session_id, new_session_id or session_id)

    def _reset(self, old_session_id='', new_session_id=''):
        self.diagnostics['session_reset_observed'] += 1
        targets = {self.session_ids[sid] for sid in (old_session_id, new_session_id) if sid in self.session_ids}
        if not targets:
            self.diagnostics['reset_target_unknown'] += 1
        for identity, binding in tuple(self.turns.items()):
            if binding[0] in targets:
                self.turns.pop(identity, None)
        for thread in targets:
            self.consumer.stop(thread, '')
        self._save_report()

    def middleware(self, *, request=None, platform='', **kwargs):
        if not self.operations.enabled or not self.operations.normalize_metadata or platform != 'discord' or not isinstance(request, dict):
            return None
        paths = {t: self.metadata_paths.get(t, '') for t in self.scopes}
        # Per-thread immutable memory snapshots; never SQLite in host hook threads.
        prefixes = {t: self.removal_prefixes(t) for t in paths}
        recognized = removal_recognition(self.vocabulary, self.owned_prefixes,
                                         self.thread_owned_prefixes, self.legacy_owned_prefixes)
        result, code = normalize_request(request, prefixes, paths, recognized=recognized)
        if code == 'unchanged':
            return None
        self.diagnostics[code] += 1
        return {'request': result, 'source': 'discord-thread-status', 'reason': code}

    def publisher(self, name):
        if not self.consumer or name not in self.operations.publishers:
            raise ValueError('publisher_not_enrolled')
        return Publisher(self.consumer, self.consumer.peer, name, self.operations.publishers[name])

    async def aclose(self):
        self.closed = True
        if self.consumer:
            self.consumer.closed = True
        # Detach observers before any potentially slow fork/boot cleanup.
        for event, callback in self.listeners:
            self.native.remove_listener(callback, event)
        self.listeners.clear()
        self._cancel_recovery()
        if self.recovery_task and self.recovery_task is not asyncio.current_task():
            await asyncio.gather(self.recovery_task, return_exceptions=True)
        if self.boot_task and not self.boot_task.done():
            self.boot_task.cancel()
            await asyncio.gather(self.boot_task, return_exceptions=True)
        await self.title_service.aclose()
        for job in self.jobs:
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        self.jobs.clear()
        self.admitting.clear()
        self.admission_tokens.clear()
        if self.consumer:
            await self.consumer.aclose()
        self._save_report()
        if self.store:
            self.store.close()
            self.store = None
        if self.session_db:
            self.session_db.close()
            self.session_db = None
        self.turns.clear()
        self.sessions.clear()
        self.session_ids.clear()
        self.bound_agents.clear()
        self.admissions.clear()
        self.activities.clear()
        self.openers.clear()
        self.pending_bindings.clear()
        self.admission_turns.clear()

    def unload(self):
        self.closed = True  # Immediate fail-closed even if the owning event loop already stopped.
        if self.consumer:
            self.consumer.closed = True
        self.title_service.close()
        loop = self.loop or self.recovery_loop
        if loop and not loop.is_closed():
            def close():
                if self.close_task is None:
                    self.close_task = loop.create_task(self.aclose(), name='discord-thread-status-close')
            loop.call_soon_threadsafe(close)


def _prompt_target_platforms(operations):
    """Freeze enabled title-target platforms; each target joins only behind its own config gate."""
    if not operations.enabled:
        return frozenset()
    return frozenset({'discord', 'telegram'} if operations.telegram.enabled else {'discord'})


def register(ctx):
    from hermes_constants import get_hermes_home
    from .cli import setup_parser, run_cli
    operations = parse_operations(ctx.get_config('operations', {}))
    target_platforms = _prompt_target_platforms(operations)
    path = ctx.get_config('vocabulary_file', '')
    if type(path) is not str or (path and not Path(path).is_absolute()):
        raise ValueError('vocabulary_file must be an explicit absolute path')
    if operations.enabled and not path:
        raise ValueError('enabled plugin requires vocabulary_file')
    config = load(path) if path else parse({})
    discord_prompt = config.discord_prompt
    if operations.enabled and len(discord_prompt) > 4000:
        raise ValueError('Frozen host prompt-section budget is 4000 characters; vocabulary exceeds it')
    runtime = Runtime(config, operations, get_hermes_home() / 'plugin_data' / 'discord-thread-status')

    # Expose a local Python API on the module instance, not a model-facing tool or global registry.
    globals()['runtime'] = runtime
    ctx.register_cli_command('thread-status', 'Validate and diagnose Discord thread status', setup_parser, run_cli)
    if operations.enabled:
        runtime.llm = ctx.llm
        ctx.register_hook('pre_gateway_dispatch', runtime.pre_gateway_dispatch)
        for name, callback in zip(HOOKS, (runtime.admitted, runtime.tool, runtime.assistant, runtime.interim,
                                         runtime.stopped, runtime.command, runtime.reset, runtime.beginning)):
            ctx.register_hook(name, callback)
        ctx.register_middleware('llm_request', runtime.middleware)
        ctx.register_system_prompt_section(
            'discord-thread-status.vocabulary',
            lambda frozen_info: (discord_prompt if frozen_info.get('platform') == 'discord' else config.prompt)
                if frozen_info.get('platform') in target_platforms else '',
            max_chars=4000)
        ctx.register_platform_handler('discord', runtime.factory)
        if operations.telegram.enabled:
            from dataclasses import replace
            from .telegram_runtime import register_telegram
            runtime.telegram = register_telegram(ctx, replace(config, channels=(), channels_present=False), operations, runtime.data_dir / 'telegram')
        ctx.on_unload(runtime.unload)
        runtime.request_recovery()
    return runtime
