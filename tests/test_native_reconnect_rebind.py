"""The Discord adapter rebuilds its client on every reconnect; the runtime must follow it."""
import asyncio
from pathlib import Path

import pytest

from thread_status.config import load
from thread_status.discord_peer import DiscordPeer
from thread_status.integration import Runtime
from thread_status.operations import parse_operations

ROOT = Path(__file__).resolve().parents[1]


class Native:
    def __init__(self):
        self.listeners = []
        self.closed = False

    def add_listener(self, callback, event):
        self.listeners.append((callback, event))

    def remove_listener(self, callback, event):
        self.listeners.remove((callback, event))

    def is_closed(self):
        return self.closed

    def is_ready(self):
        return not self.closed

    def get_channel(self, _):
        return None


class Consumer:
    def __init__(self, native):
        self.peer = DiscordPeer(native)
        self.worker = object()


def runtime(tmp_path):
    rt = Runtime(load(ROOT / 'examples/discord.yaml'), parse_operations({'enabled': True}),
                 tmp_path / 'home/plugin_data/discord-thread-status')
    rt.boot_task = object()  # boot is not under test; keep factory from starting it
    return rt


@pytest.mark.asyncio
async def test_reconnect_rebinds_listeners_and_peer_to_new_client(tmp_path):
    rt = runtime(tmp_path)
    old, new = Native(), Native()
    rt.factory(old, None)
    rt.consumer = Consumer(old)
    assert len(old.listeners) == 5

    old.closed = True  # adapter closed the client before rebuilding it
    rt.factory(new, None)

    assert rt.native is new
    assert rt.consumer.peer.native is new
    assert old.listeners == [] and len(new.listeners) == 5
    assert rt.diagnostics['native_rebound'] == 1
    assert rt.diagnostics['multiple_adapters_refused'] == 0
    assert bool(rt.native.is_ready() and rt.consumer and not rt.closed)


@pytest.mark.asyncio
async def test_second_live_client_is_still_refused(tmp_path):
    rt = runtime(tmp_path)
    first, second = Native(), Native()
    rt.factory(first, None)
    rt.consumer = Consumer(first)

    rt.factory(second, None)

    assert rt.native is first and rt.consumer.peer.native is first
    assert second.listeners == [] and len(first.listeners) == 5
    assert rt.diagnostics['multiple_adapters_refused'] == 1


@pytest.mark.asyncio
async def test_rebind_on_another_loop_is_refused(tmp_path):
    rt = runtime(tmp_path)
    old, new = Native(), Native()
    rt.factory(old, None)
    old.closed = True
    rt.loop = asyncio.new_event_loop()
    try:
        rt.factory(new, None)
    finally:
        rt.loop.close()
    assert rt.native is old and new.listeners == []
    assert rt.diagnostics['native_rebind_loop_mismatch'] == 1
