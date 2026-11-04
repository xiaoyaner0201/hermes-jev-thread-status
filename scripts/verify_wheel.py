"""Executed from isolated cwd, after a task-local wheel install."""
import importlib.metadata
from pathlib import Path
import sys
import thread_status
from thread_status.config import parse
from thread_status.operations import parse_operations

assert Path(thread_status.__file__).is_relative_to(Path(sys.argv[1]))
assert not parse({}).prefixes and not parse_operations({}).enabled
entry = next(e for e in importlib.metadata.entry_points(group='hermes_agent.plugins') if e.name == 'discord-thread-status')
assert entry.load().__name__ == 'register'
print('Verified wheel imports, defaults-off and native plugin entry point: ' + str(thread_status.__file__))
