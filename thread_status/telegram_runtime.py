"""Telegram ingress only; all judgement, forks, stop and pending work use Runtime/Consumer."""
import asyncio
from collections import Counter, OrderedDict
from dataclasses import replace
from pathlib import Path

from .integration import Runtime, HOOKS
from .telegram_peer import TelegramPeer
from .telegram_scope import TelegramEnrollment, target_key, split_target

OBSERVER_GROUP = -918  # Dedicated group: never hoisted into core's 0/99 first-match lanes.


class TelegramRuntime(Runtime):
    platform = 'telegram'
    handler_group = OBSERVER_GROUP

    def __init__(self, config, operations, data_dir):
        # Runtime derives the Hermes home from the Discord data path. Keep that
        # derivation while putting this independent consumer's state in /telegram.
        super().__init__(config, replace(operations, scopes={}, publishers={}, archive_enabled=False,
                                        exclusive_archive_writer=False), Path(data_dir).parent)
        self.data_dir = Path(data_dir)
        self.observed = OrderedDict()
        self.waiting = OrderedDict()
        self.service_versions = OrderedDict()
        self.handler = None

    def initial_scopes(self):
        return {}

    def make_peer(self):
        return TelegramPeer(self.native.bot, self.observed)

    def _refresh_metadata_paths(self):
        pass  # Topic names do not populate Source/chat_topic; no metadata normalizer.

    def report(self):
        return {'enabled': self.operations.enabled and self.operations.telegram.enabled,
                'connected': bool(self.native and self.consumer and not self.closed),
                'config_revision': self.config.revision, 'enrolled_threads': len(self.scopes),
                'dynamic_threads': len(self.consumer.dynamic_scopes) if self.consumer else 0,
                'diagnostics': dict(self.diagnostics + (self.consumer.diagnostics if self.consumer else Counter())),
                'renames': self.rename_report(),
                'readback': 'last-known service-message or acknowledged-write name; no Bot API GET',
                'archive_writer': 'disabled: Telegram archival/receipts unsupported'}

    def rename_report(self):
        report = self.consumer.rename_report() if self.consumer else {'pending_count': 0, 'threads': {}}
        if self.consumer:
            peer = self.consumer.peer
            for target, state in report['threads'].items():
                state.update(awaiting_name=peer.awaiting_name(target), uncertain_reason=peer.uncertain_reason(target))
        return report

    def factory(self, native, adapter):
        if not self.operations.enabled or not self.operations.telegram.enabled or self.closed:
            return
        if self.native is native:
            return
        if self.native is not None:
            self.diagnostics['multiple_adapters_refused'] += 1
            return
        from telegram import Update
        from telegram.ext import TypeHandler
        self.native, self.loop = native, asyncio.get_running_loop()
        async def startup():
            if self.consumer is None:
                await self._boot()
        self.boot_task = self.loop.create_task(startup(), name='telegram-thread-status-startup')
        self.handler = TypeHandler(Update, self.observe, block=False)
        native.add_handler(self.handler, group=self.handler_group)

    def _target(self, source):
        if not self.operations.enabled or not self.operations.telegram.enabled:
            return None
        try:
            raw = source.get('thread_id')
            if type(raw) is str and raw.startswith('telegram:'):
                chat, topic = split_target(raw)
            else:
                chat, topic = source.get('chat_id'), raw
            if (source.get('chat_type') not in ('group', 'forum')
                    or not self.operations.telegram.allows(chat, topic)):
                return None
            return target_key(chat, topic)
        except ValueError:
            return None

    async def observe(self, update, context):
        # block=False callback never stops propagation, returns handled, sends,
        # reads remote state, or awaits model work. Errors are fail-open to core.
        if self.closed or not self.operations.enabled or not self.operations.telegram.enabled:
            return
        try:
            if self.boot_task and not self.consumer:
                await self.boot_task
            if not self.consumer:
                return
            message = update.effective_message
            if message is None or message.chat.type != 'supergroup' or message.chat.is_forum is not True:
                return
            topic = str(message.message_thread_id) if message.message_thread_id is not None else ''
            source = {'chat_id': str(message.chat.id), 'thread_id': topic, 'chat_type': 'forum'}
            target = self._target(source)
            if not target:
                return
            peer = self.consumer.peer
            service = message.forum_topic_created or message.forum_topic_edited
            if service is not None:
                created = message.forum_topic_created is not None
                actor = message.from_user if message.sender_chat is None else None
                if not created and target not in self.scopes and peer.untracked_own_echo(target, actor):
                    return  # Fully forgotten echoes cannot recreate watermarks/uncertainty.
                version = (message.date.timestamp(), message.message_id)
                if version <= self.service_versions.get(target, (-1, -1)):
                    return
                self.service_versions[target] = version
                self.service_versions.move_to_end(target)
                while len(self.service_versions) > 1024:
                    self.service_versions.popitem(last=False)
                changed = peer.observe_name(target, service.name, created=created, actor=actor)
                if changed and target in self.scopes:
                    # External/native names are business lineage, not a proposal
                    # to overwrite. Only reapply the currently owned status.
                    pending = self.consumer.rename_pending.get(target)
                    if pending:
                        self.consumer.rename_pending[target] = replace(pending, base=None, expected=None,
                                                                        business_lineage=None, business_token=None)
                    display = self.consumer.current_status.get(target)
                    prefix = next((p for p in self.config.prefixes if p.display == display), None)
                    if prefix:
                        from .engine import Event
                        event = Event(target, 'command' if target in self.consumer.stopped else 'user_message',
                                      f'topic-name:{peer.serial}', self.consumer.generations[target], '')
                        self._spawn_enrollment(self.consumer._rename, event, self.config, prefix)
                return
            author = message.from_user
            if author is None or author.is_bot is not False or message.sender_chat is not None:
                return
            key = (target, str(message.message_id))
            self.observed[key] = {'id': key[1], 'author_id': str(author.id), 'bot': False,
                                  'content': message.text or message.caption or '',
                                  'delivered_at': (message.edit_date or message.date).timestamp()}
            self.observed.move_to_end(key)
            while len(self.observed) > 1024:
                self.observed.popitem(last=False)
            # Harnesses and production share this exact identity cache.
            peer.messages = self.observed
            if update.edited_message is not None:
                if target in self.scopes:
                    self.consumer.human_activity(target)
                return
            if target in self.scopes and key not in self.admissions:
                self._observe_human(*key)
            waiting = self.waiting.pop(key, None)
            if waiting:
                self._enqueue_admission(*waiting)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.diagnostics['telegram_observer_failed'] += 1

    def admitted(self, *, platform='', source=None, session_key='', message_id='', text='', **kwargs):
        if platform != 'telegram' or type(source) is not dict:
            return None
        bounded = {key: source.get(key) for key in ('chat_id', 'thread_id', 'chat_type', 'user_id')}
        self.post(self._enqueue_admission, bounded, session_key, str(message_id), text[:8000])
        return None

    def _enqueue_admission(self, source, key, message, text):
        target = self._target(source)
        if not target or (target, message) in self.admissions:
            return
        if (target, message) not in self.observed:
            self.waiting[(target, message)] = (source, key, message, text)
            while len(self.waiting) > 128:
                self.waiting.popitem(last=False)
            return  # PTB block=False observation can arrive after core admission.
        generation = self._observe_human(target, message) if target in self.scopes else None
        token = object()
        self.admission_tokens[target] = token
        normalized = {**source, 'thread_id': target, 'scope_id': split_target(target)[0]}
        job = self._spawn_enrollment(self._admission_job, normalized, key, message, text, generation, token)
        if job:
            self.admitting[target] = job
            def finished(done):
                if self.admitting.get(target) is done:
                    self.admitting.pop(target, None)
                if self.admission_tokens.get(target) is token:
                    self.admission_tokens.pop(target, None)
            job.add_done_callback(finished)
        elif self.admission_tokens.get(target) is token:
            self.admission_tokens.pop(target, None)

    async def _admission_job(self, source, key, message, text, generation, token):
        await self._admit(source, key, message, text, generation, admission_token=token)

    async def _admit(self, source, session_key, message_id, text, expected_generation, *, context_only=False,
                     admission_token=None):
        target = self._target(source)
        if not target or not self.consumer:
            return
        source = {**source, 'thread_id': target, 'scope_id': split_target(target)[0]}
        observed = self.observed.get((target, message_id))
        if not observed or observed['author_id'] != source.get('user_id'):
            self.diagnostics['admission_identity_unproven'] += 1
            return
        self.consumer.enrollment_pins[target] += 1
        try:
            await self._verify_admission(source, session_key, message_id, text, expected_generation,
                                         context_only=context_only, admission_token=admission_token)
        finally:
            self.consumer.enrollment_pins[target] -= 1
            if not self.consumer.enrollment_pins[target]:
                self.consumer.enrollment_pins.pop(target, None)

    async def _ensure_enrolled(self, source):
        target = self._target(source)
        if not target or not any(t == target for t, _ in self.observed):
            return None
        chat, _ = split_target(target)
        scope = TelegramEnrollment(target, chat, chat, target, 'task', True)
        before = set(self.consumer.dynamic_scopes)
        if not self.consumer.enroll(scope):
            return None
        for evicted in before - self.consumer.dynamic_scopes.keys():
            self._forget_scope(evicted)
        if target not in before:
            self.diagnostics['enroll_dynamic'] += 1
        return scope

    def _forget_scope(self, target):
        super()._forget_scope(target)
        self.consumer.peer.forget(target)
        self.service_versions.pop(target, None)
        for rows in (self.observed, self.waiting):
            for key in tuple(rows):
                if key[0] == target:
                    rows.pop(key, None)

    def command(self, *, platform='', **kwargs):
        if platform == 'telegram' and self.operations.enabled and self.operations.telegram.enabled:
            return super().command(platform='discord', **kwargs)

    def stopped(self, *, platform='', **kwargs):
        if platform == 'telegram' and self.operations.enabled and self.operations.telegram.enabled:
            return super().stopped(platform='discord', **kwargs)

    def reset(self, *, platform='', **kwargs):
        if platform == 'telegram' and self.operations.enabled and self.operations.telegram.enabled:
            return super().reset(platform='discord', **kwargs)

    def _stopped(self, key, reason):
        if key not in self.sessions and reason in ('stop_command', 'stop_command_handler'):
            self._enroll_control(key, '', reason)
            return
        super()._stopped(key, reason)

    def _command_source(self, key):
        from hermes_constants import get_hermes_home
        from hermes_cli.profiles import get_active_profile_name
        from gateway.session import profile_from_session_key_namespace
        parts = key.split(':') if type(key) is str else []
        if (len(parts) not in (6, 7) or parts[0] != 'agent' or not parts[1]
                or parts[2] != 'telegram' or parts[3] not in ('group', 'forum')
                or get_hermes_home().resolve() != self.home.resolve()
                or profile_from_session_key_namespace(parts[1]) != get_active_profile_name()):
            return None
        source = {'chat_id': parts[4], 'thread_id': parts[5], 'chat_type': parts[3]}
        target = self._target(source)
        observed = next(((mid, m) for (t, mid), m in reversed(self.observed.items()) if t == target), None)
        if not target or not observed:
            return None
        mid, message = observed
        if (not message['content'].startswith('/')
                or (len(parts) == 7 and parts[6] != message['author_id'])):
            return None
        return {**source, 'thread_id': target, 'scope_id': parts[4], 'message_id': mid,
                'user_id': message['author_id'], 'command': message['content']}

    async def aclose(self):
        if self.handler is not None and self.native:
            self.native.remove_handler(self.handler, group=self.handler_group)
            self.handler = None
        await super().aclose()
        if self.consumer:
            self.consumer.peer.clear()
        self.observed.clear()
        self.waiting.clear()
        self.service_versions.clear()


def register_telegram(ctx, config, operations, data_dir):
    runtime = TelegramRuntime(config, operations, data_dir)
    runtime.llm = ctx.llm
    callbacks = (runtime.admitted, runtime.tool, runtime.assistant, runtime.interim,
                 runtime.stopped, runtime.command, runtime.reset, runtime.beginning)
    for name, callback in zip(HOOKS, callbacks):
        ctx.register_hook(name, callback)
    ctx.register_platform_handler('telegram', runtime.factory)
    ctx.on_unload(runtime.unload)
    return runtime
