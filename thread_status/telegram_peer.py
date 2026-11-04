"""PTB facade. get_thread is LAST-KNOWN state, never a remote GET (none exists)."""
from collections import OrderedDict, deque
from dataclasses import dataclass
from .telegram_scope import TelegramView, split_target
from .titles import strip_prefixes


class UnknownTopicName(ValueError):
    pass


@dataclass(frozen=True)
class KnownName:
    name: str
    revision: int
    external: bool = False
    write_sequence: int = 0
    lineage: int = 0


@dataclass
class WriteAttempt:
    name: str
    sequence: int
    previous: KnownName
    acknowledged: bool = False
    finished: bool = False
    echoed: bool = False


RECENT_ATTEMPTS = 8


class TelegramPeer:
    def __init__(self, bot, messages=None):
        self.native = bot
        self.names = OrderedDict()
        self.messages = messages if messages is not None else OrderedDict()
        self.serial = 0
        self.write_serial = 0
        self.attempts = OrderedDict()
        self.uncertain = OrderedDict()

    def forget(self, target):
        """Discard a retired target's state without reviving an uncertain name."""
        for rows in (self.names, self.attempts, self.uncertain):
            rows.pop(target, None)
        for key in tuple(self.messages):
            if key[0] == target:
                self.messages.pop(key, None)

    def clear(self):
        """Called only after all in-flight writers have been cancelled/joined."""
        for rows in (self.names, self.attempts, self.uncertain, self.messages):
            rows.clear()

    def untracked_own_echo(self, target, actor):
        if (actor is None or target in self.names or target in self.attempts
                or target in self.uncertain or any(t == target for t, _ in self.messages)):
            return False
        try:
            return actor.id == self.native.id  # Cached PTB identity only.
        except RuntimeError:
            return False

    def observe_name(self, target, name, *, created=False, actor=None):
        if type(name) is not str or not name:
            return False  # An icon-only edit has name=None, not an empty replacement.
        if not created and actor is not None:
            try:
                own_id = self.native.id  # PTB's cached get_me user; no network call.
            except RuntimeError:
                own_id = None  # Application has not initialized its Bot yet.
            if own_id is None and actor.is_bot:
                self._park(target, 'bot_identity_unavailable')
                return False
            if actor.id == own_id:
                self._observe_echo(target, name)
                return False  # Never invalidate an approved proposal for our echo.
        previous = self.names.get(target)
        if created and previous and previous.name == name and target not in self.uncertain:
            return False
        # Every accepted external edit fences acknowledgements and proposals,
        # even a restoration of the cached pre-request name. Service versions
        # deduplicate ingress; text equality does not establish event identity.
        self.serial += 1
        self.names[target] = KnownName(name, self.serial, not created or bool(previous and previous.external),
                                       lineage=self.serial)
        self.uncertain.pop(target, None)
        self.names.move_to_end(target)
        while len(self.names) > 1024:
            evicted, _ = self.names.popitem(last=False)
            self.attempts.pop(evicted, None)
            self.uncertain.pop(evicted, None)
        return True

    def _park(self, target, reason):
        self.uncertain[target] = reason
        self.uncertain.move_to_end(target)
        while len(self.uncertain) > 1024:
            evicted, _ = self.uncertain.popitem(last=False)
            self.names.pop(evicted, None)  # Eviction must not make a stale baseline usable.
            self.attempts.pop(evicted, None)
        previous = self.names.get(target)
        if previous:
            # Invalidate the pointer fence too: a later ack cannot cover uncertainty.
            self.serial += 1
            self.names[target] = KnownName(previous.name, self.serial, previous.external,
                                           previous.write_sequence, self.serial)

    def _observe_echo(self, target, name):
        matches = [attempt for attempt in self.attempts.get(target, ()) if attempt.name == name]
        if len(matches) != 1:
            self._park(target, 'own_echo_unknown' if not matches else 'own_echo_ambiguous')
            return
        attempt = matches[0]
        attempt.echoed = True
        known = self.names.get(target)
        if attempt.acknowledged and known and known.write_sequence >= attempt.sequence:
            return  # Includes delayed echoes older than the newest acknowledged name.
        if not attempt.finished and known is attempt.previous and not self.awaiting_name(target):
            return  # Echo before ack: the ack alone will advance last-known state.
        self._park(target, 'own_echo_order_uncertain')

    def business_projection_allowed(self, target):
        known = self.names.get(target)
        return bool(known and not known.external and not self.awaiting_name(target))

    def business_projection_token(self, target):
        return self.names[target].lineage if self.business_projection_allowed(target) else None

    def business_projection_valid(self, target, token):
        return token is not None and self.business_projection_token(target) == token

    def awaiting_name(self, target):
        return bool(self.uncertain_reason(target))

    def uncertain_reason(self, target):
        return self.uncertain.get(target, '' if target in self.names else 'name_unobserved')

    async def get_thread(self, target):
        chat, _ = split_target(target)
        known = self.names.get(target)
        if self.awaiting_name(target):
            raise UnknownTopicName(self.uncertain_reason(target))
        # manage_threads here means "write may be attempted", not a fetched permission.
        # Bot API remains the authority; Forbidden goes through backoff/circuit handling.
        return TelegramView(target, chat, chat, known.name, 'forum_topic', False, False, True)

    async def rename(self, target, name):
        from telegram.error import BadRequest
        chat, topic = split_target(target)
        previous = self.names.get(target)
        if self.awaiting_name(target):
            raise UnknownTopicName(self.uncertain_reason(target))
        self.write_serial += 1
        attempt = WriteAttempt(name, self.write_serial, previous)
        self.attempts.setdefault(target, deque(maxlen=RECENT_ATTEMPTS)).append(attempt)
        self.attempts.move_to_end(target)
        while len(self.attempts) > 1024:
            self.attempts.popitem(last=False)
        try:
            try:
                result = await self.native.edit_forum_topic(chat_id=int(chat), message_thread_id=int(topic), name=name)
                if result is not True:
                    raise ValueError('telegram_edit_unconfirmed')
            except BadRequest as error:
                message = str(error).lower().replace('_', ' ')
                if message.strip() not in ('topic not modified', 'bad request: topic not modified'):
                    raise
            attempt.acknowledged = True
            # Do not cover a concurrent external edit/uncertainty with a stale ack.
            if self.names.get(target) is previous:
                self.serial += 1
                self.names[target] = KnownName(name, self.serial, previous.external, attempt.sequence,
                                               previous.lineage)
        finally:
            attempt.finished = True
            if attempt.echoed and not attempt.acknowledged:
                self._park(target, 'own_echo_unacknowledged')

    async def get_message(self, target, message):
        # No Bot API getMessage either. Identity is attested by this process's PTB Update.
        return self.messages[(target, message)]

    @staticmethod
    def render_title(title, display, prefixes):
        base = strip_prefixes(title, (*prefixes, display)).strip()
        desired = display + ' ' + base
        # Bot API topic names are 1..128 characters. Never truncate external business names.
        return desired if base and len(desired) <= 128 else None

    async def archive(self, target, archived):
        raise ValueError('telegram_archival_not_supported')

    async def page(self, target, after):
        raise ValueError('telegram_history_not_available')
