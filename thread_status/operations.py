"""Installation/adapter policy, separate from the approved status vocabulary."""
from dataclasses import dataclass
from .config import mapping, boolean, text, ConfigError
from .closure import Enrollment
from .telegram_scope import TelegramPolicy, parse_telegram


@dataclass(frozen=True)
class Operations:
    enabled: bool
    title_updates: bool
    jev_enabled: bool
    archive_enabled: bool
    exclusive_archive_writer: bool
    normalize_metadata: bool
    scopes: dict
    publishers: dict
    enroll_parents: frozenset = frozenset()
    exclude_threads: frozenset = frozenset()
    normalize_context: bool = False
    kickoff_trusted_user_id: str = ''
    kickoff_plugin_id: str = ''
    telegram: TelegramPolicy = TelegramPolicy()


def discord_id(value):
    value = text(value, 20)
    if not value.isascii() or not value.isdigit() or value.startswith('0'):
        raise ConfigError('Discord IDs must be literal decimal strings')
    return value


def id_list(raw, key, limit):
    rows = raw.get(key, [])
    if type(rows) is not list or len(rows) > limit:
        raise ConfigError(f'{key} must be a list of at most {limit}')
    values = frozenset(discord_id(value) for value in rows)
    if len(values) != len(rows):
        raise ConfigError(f'Duplicate {key} ID')
    return values


def parse_operations(raw):
    fields = ('enabled', 'title_updates', 'jev_enabled', 'archive_enabled',
              'exclusive_archive_writer', 'normalize_metadata', 'normalize_context', 'enrollments', 'publishers',
              'enroll_parents', 'exclude_threads', 'kickoff_trusted_user_id', 'kickoff_plugin_id', 'telegram')
    mapping(raw, fields)
    flags = {key: boolean(raw.get(key, False)) for key in fields[:7]}
    rows = raw.get('enrollments', [])
    if type(rows) is not list or len(rows) > 128:
        raise ConfigError('enrollments must be a list of at most 128')
    scopes = {}
    for row in rows:
        mapping(row, ('thread_id', 'guild_id', 'parent_id', 'task_id', 'kind', 'keep_open'))
        ids = []
        for key in ('thread_id', 'guild_id', 'parent_id'):
            ids.append(discord_id(row.get(key)))
        task = text(row.get('task_id'), 200)
        kind = row.get('kind')
        if kind not in ('task', 'intake', 'chat') or type(kind) is not str:
            raise ConfigError('Enrollment kind must be task/intake/chat')
        if ids[0] in scopes:
            raise ConfigError('Duplicate thread enrollment')
        scopes[ids[0]] = Enrollment(*ids, task, kind, boolean(row.get('keep_open', True)))
    publishers = mapping(raw.get('publishers', {}), raw.get('publishers', {}).keys() if type(raw.get('publishers', {})) is dict else ())
    if len(publishers) > 32:
        raise ConfigError('Too many publishers')
    for name, author in publishers.items():
        text(name, 100)
        if type(author) is not str or not author.isascii() or not author.isdigit():
            raise ConfigError('Publisher author ID must be literal decimal string')
    parents = id_list(raw, 'enroll_parents', 64)
    excluded = id_list(raw, 'exclude_threads', 512)
    if scopes.keys() & excluded:
        raise ConfigError('Static enrollment overlaps exclude_threads')
    kickoff_user = raw.get('kickoff_trusted_user_id', '')
    kickoff_plugin = raw.get('kickoff_plugin_id', '')
    if kickoff_user:
        kickoff_user = discord_id(kickoff_user)
    elif kickoff_user != '':
        raise ConfigError('kickoff_trusted_user_id must be a Discord ID or empty')
    if type(kickoff_plugin) is not str or len(kickoff_plugin) > 100:
        raise ConfigError('kickoff_plugin_id must be a short string')
    return Operations(**flags, scopes=scopes, publishers=dict(publishers),
                      enroll_parents=parents, exclude_threads=excluded,
                      kickoff_trusted_user_id=kickoff_user,
                      kickoff_plugin_id=kickoff_plugin,
                      telegram=parse_telegram(raw.get('telegram', {})))
