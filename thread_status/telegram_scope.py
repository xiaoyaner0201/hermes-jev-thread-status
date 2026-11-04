"""Telegram-only identities and strict, opt-in forum enrollment policy."""
from dataclasses import dataclass
from .config import ConfigError, mapping, boolean, text
from .closure import Enrollment, ThreadView


def chat_id(value):
    value = text(value, 21)
    if (not value.startswith('-') or not value[1:].isascii() or not value[1:].isdigit()
            or value[1:].startswith('0')):
        raise ConfigError('Telegram supergroup IDs must be negative literal decimal strings')
    return value


def topic_id(value):
    value = text(value, 20)
    if not value.isascii() or not value.isdigit() or value.startswith('0'):
        raise ConfigError('Telegram topic IDs must be positive literal decimal strings')
    return value


def target_key(chat, topic):
    return f'telegram:{chat_id(chat)}:{topic_id(topic)}'


def split_target(value):
    if type(value) is not str:
        raise ConfigError('Telegram exclusion must be a qualified topic key')
    parts = value.split(':')
    if len(parts) != 3 or parts[0] != 'telegram':
        raise ConfigError('Telegram exclusion must be telegram:<chat_id>:<thread_id>')
    target_key(parts[1], parts[2])
    return parts[1], parts[2]


@dataclass(frozen=True)
class TelegramPolicy:
    enabled: bool = False
    enroll_chats: frozenset = frozenset()
    exclude_topics: frozenset = frozenset()

    def allows(self, chat, topic):
        try:
            key = target_key(chat, topic)
        except ValueError:
            return False
        return (self.enabled and chat in self.enroll_chats and topic != '1'
                and key not in self.exclude_topics)


def parse_telegram(raw):
    mapping(raw, ('enabled', 'enroll_chats', 'exclude_topics'))
    values = {}
    for key, limit, validate in (('enroll_chats', 64, chat_id), ('exclude_topics', 512, split_target)):
        rows = raw.get(key, [])
        if type(rows) is not list or len(rows) > limit:
            raise ConfigError(f'Telegram {key} must be a list of at most {limit}')
        for value in rows:
            validate(value)
        if len(set(rows)) != len(rows):
            raise ConfigError(f'Duplicate Telegram {key}')
        values[key] = frozenset(rows)
    return TelegramPolicy(boolean(raw.get('enabled', False)), **values)


@dataclass(frozen=True)
class TelegramEnrollment(Enrollment):
    platform: str = 'telegram'


@dataclass(frozen=True)
class TelegramView(ThreadView):
    platform: str = 'telegram'


def permitted_topic(view, scope):
    return (type(view) is TelegramView and type(scope) is TelegramEnrollment
            and view.thread == scope.thread and view.guild == scope.guild
            and view.parent == scope.parent and view.kind == 'forum_topic'
            and view.manage_threads is True and view.locked is False)


def context_route(data):
    """Translate only a validated Telegram route; Discord data is never rewritten."""
    try:
        key = target_key(data['CHAT_ID'], data['THREAD_ID'])
    except ValueError:
        return False
    if (data['CHAT_TYPE'] not in ('forum', 'group') or data['THREAD_ID'] == '1'
            or data['SCOPE_ID'] not in ('', data['CHAT_ID']) or data['PARENT_CHAT_ID']):
        return False
    data['THREAD_ID'], data['SCOPE_ID'] = key, data['CHAT_ID']
    return True
