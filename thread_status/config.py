"""Immutable status vocabulary. Operational settings deliberately live elsewhere."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re
from pathlib import Path
from types import MappingProxyType
from typing import Mapping
import yaml

EVENTS = ('user_message', 'tool_message', 'assistant_message')


class ConfigError(ValueError):
    pass


def mapping(value, allowed):
    if type(value) is not dict or set(value) - set(allowed):
        raise ConfigError('Expected mapping with known fields')
    return value


def text(value, maximum):
    if (type(value) is not str or not value.strip() or len(value) > maximum
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise ConfigError('Expected bounded, nonblank, single-line text')
    return value


def boolean(value):
    if type(value) is not bool:
        raise ConfigError('Expected boolean')
    return value


@dataclass(frozen=True)
class Prefix:
    display: str
    description: str
    triggers: Mapping[str, str]
    commands: tuple[str, ...]
    auto_close: bool
    delay: int | None


@dataclass(frozen=True)
class Route:
    direct: Prefix | None = None
    candidates: tuple[Prefix, ...] = ()


@dataclass(frozen=True)
class ChannelRules:
    parents: tuple[str, ...]
    name: str
    config: 'Config'


@dataclass(frozen=True)
class Config:
    enabled: Mapping[str, bool]
    prefixes: tuple[Prefix, ...]
    revision: str
    prompt: str
    auto_title: bool = False
    channels: tuple[ChannelRules, ...] = ()
    # Empty channels is still an explicit opt-in to thread-aware removal.
    channels_present: bool = False

    def for_parent(self, parent):
        return next((row.config for row in self.channels if parent in row.parents), self)

    def for_scope(self, scope):
        # Telegram topics have no Discord parent, even if their numeric IDs coincide.
        return self if getattr(scope, 'platform', None) == 'telegram' else self.for_parent(getattr(scope, 'parent', None))

    @property
    def displays(self):
        return tuple(dict.fromkeys(p.display for c in (self, *(r.config for r in self.channels))
                                   for p in c.prefixes))

    @property
    def discord_prompt(self):
        if not self.channels:
            return self.prompt
        lines = ['Per-channel replacements (Discord parent IDs; unmatched parents use defaults):']
        for row in self.channels:
            lines.append('name=' + json.dumps(row.name, ensure_ascii=False) + '; parents=' + ','.join(row.parents)
                         + '; revision=' + row.config.revision)
            lines.extend(p.display + ': ' + p.description for p in row.config.prefixes)
        return self.prompt + '\n' + '\n'.join(lines)

    def rule_sets(self):
        return [{'name': name, 'parent_count': count, 'revision': c.revision[:12],
                 'prefix_count': len(c.prefixes)}
                for name, count, c in [('default', 0, self),
                    *((r.name, len(r.parents), r.config) for r in self.channels)]]

    def route(self, event, command=''):
        if event == 'command':
            return Route(next((p for p in self.prefixes if command in p.commands), None))
        if event not in EVENTS or not self.enabled[event]:
            return Route()
        direct = next((p for p in self.prefixes if p.triggers[event] == 'direct'), None)
        return Route(direct) if direct else Route(candidates=tuple(p for p in self.prefixes if p.triggers[event] == 'jev'))

    def canonical_command(self, command):
        for prefix in self.prefixes:
            matching = [c for c in prefix.commands if c.split()[0] == command]
            if command in matching:
                return command, False
            if matching:
                return '', True
        return '', False


def _parse_set(raw):
    mapping(raw, ('triggers', 'prefixes', 'auto_title'))
    auto_title = boolean(raw.get('auto_title', False))
    switches = mapping(raw.get('triggers', {}), EVENTS)
    enabled = MappingProxyType({e: boolean(switches.get(e, False)) for e in EVENTS})
    rows = raw.get('prefixes', [])
    if type(rows) is not list or len(rows) > 200:
        raise ConfigError('prefixes must be a list of at most 200 entries')
    prefixes = []
    seen = set()
    canonical = []
    for row in rows:
        mapping(row, ('display', 'description', 'triggers', 'auto_close', 'auto_close_delay_seconds'))
        display = text(row.get('display'), 40)
        description = text(row.get('description'), 2000)
        if display in seen:
            raise ConfigError('Duplicate display')
        seen.add(display)
        triggers = mapping(row.get('triggers', {}), (*EVENTS, 'command_list'))
        local = {e: triggers.get(e, 'off') for e in EVENTS}
        if any(type(v) is not str or v not in ('off', 'direct', 'jev') for v in local.values()):
            raise ConfigError('Event mode must be off/direct/jev')
        commands = triggers.get('command_list', [])
        if type(commands) is not list or len(commands) > 100:
            raise ConfigError('command_list must be a bounded list')
        for command in commands:
            text(command, 200)
            if not command.startswith('/') or command != command.strip():
                raise ConfigError('Commands must be literal full slash commands')
        close = boolean(row.get('auto_close', False))
        delay = row.get('auto_close_delay_seconds')
        if close or 'auto_close_delay_seconds' in row:
            if type(delay) is not int or delay < 0:
                raise ConfigError('auto_close_delay_seconds must be an explicit nonnegative int')
        prefixes.append(Prefix(display, description, MappingProxyType(local), tuple(commands), close, delay))
        canonical.append({'display': display, 'description': description, 'triggers': {**local, 'command_list': commands},
                          'auto_close': close, 'auto_close_delay_seconds': delay})
    snapshot = json.dumps({'auto_title': auto_title, 'triggers': dict(enabled), 'prefixes': canonical}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    policy = '\n'.join(p.display + ': ' + p.description +
                       '; commands=' + ','.join(p.commands) +
                       f'; auto_close={str(p.auto_close).lower()}; delay={p.delay}' for p in prefixes)
    prompt = ('Discord thread status vocabulary (descriptive only; no tools or authority granted). '
              'Do not claim a rename, delivery or archive. Natural visible replies only. '
              'Completion and eligibility for closure are separate; delivery is not reading.\n' + policy)
    return Config(enabled, tuple(prefixes), sha256(snapshot.encode()).hexdigest(), prompt, auto_title)


def parse(raw):
    mapping(raw, ('triggers', 'prefixes', 'auto_title', 'channels'))
    defaults = {k: v for k, v in raw.items() if k != 'channels'}
    config = _parse_set(defaults)
    rows = raw.get('channels', [])
    if type(rows) is not list or len(rows) > 64:
        raise ConfigError('channels must be a list of at most 64 entries')
    seen, channels = set(), []
    # Reuse the installation policy's literal ID validator, without normalizing IDs.
    from .operations import discord_id
    for row in rows:
        mapping(row, ('parents', 'name', 'triggers', 'prefixes', 'auto_title'))
        parents = row.get('parents')
        if type(parents) is not list or not parents or len(parents) > 200:
            raise ConfigError('parents must be a non-empty list of at most 200 IDs')
        for parent in parents:
            discord_id(parent)
            if parent in seen:
                raise ConfigError('Duplicate channel parent ID')
            seen.add(parent)
        if len(seen) > 200:
            raise ConfigError('channels may contain at most 200 parent IDs total')
        name = text(row['name'], 100) if 'name' in row else ''
        effective = _parse_set({**defaults, **{k: v for k, v in row.items()
                                              if k in ('triggers', 'prefixes', 'auto_title')}})
        channels.append(ChannelRules(tuple(sorted(parents)), name, effective))
    return replace(config, channels=tuple(sorted(channels, key=lambda r: r.parents[0])),
                   channels_present=True) if 'channels' in raw else config


class UniqueLoader(yaml.SafeLoader):
    pass


# YAML 1.2-style booleans: an unquoted local mode `off` is text, not False.
# Copy resolver lists; never change the host's global PyYAML loader behavior.
UniqueLoader.yaml_implicit_resolvers = {
    key: [(tag, regex) for tag, regex in entries if tag != 'tag:yaml.org,2002:bool']
    for key, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
UniqueLoader.add_implicit_resolver('tag:yaml.org,2002:bool', re.compile(r'^(?:true|false)$', re.IGNORECASE), list('tTfF'))


def _unique(loader, node):
    result = {}
    for k, v in node.value:
        key = loader.construct_object(k)
        if type(key) is not str:
            raise ConfigError('YAML mapping keys must be strings')
        if key in result:
            raise ConfigError('Duplicate YAML key')
        result[key] = loader.construct_object(v)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique)


def load(path):
    data = Path(path).read_text(encoding='utf-8')
    if len(data) > 524288:
        raise ConfigError('Configuration too large')
    raw = yaml.load(data, Loader=UniqueLoader)
    return parse({} if raw is None else raw)
