"""Proposal-lifetime fences and permissive Discord facade; no live transports."""
import asyncio
from types import SimpleNamespace

import pytest

from rename_clock import settle
from test_telegram_state_attacks import external
from test_telegram import TARGET, admitted, runtime_at, seed, update
from test_tail_titles import vocabulary
from thread_status.discord_peer import DiscordPeer
from thread_status.engine import Consumer, Event
from thread_status.jev import Decision


class ProposalProbe:
    def __init__(self, pause_at, title, choice):
        self.pause_at, self.title, self.choice = pause_at, title, choice
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.commits = []
        self.proposal = title + ' approved new topic'

    async def pause(self, stage):
        if self.pause_at == stage:
            self.entered.set()
            await self.release.wait()

    async def decide(self, *args):
        await self.pause('decision')
        return Decision(self.choice, False, False, rename=True, ambiguous=self.pause_at == 'auxiliary')

    def snapshot(self, session):
        return self.title

    async def generate(self, *args):
        await self.pause('generation')
        return self.proposal

    async def assess(self, *args):
        await self.pause('auxiliary')
        return self.choice, self.proposal

    def commit(self, session, snapshot, proposal):
        assert snapshot == self.title
        self.commits.append(proposal)
        self.title = proposal
        return True

    async def aclose(self):
        pass


def pause_read(peer, probe):
    original = peer.get_thread
    reads = 0
    async def get_thread(thread):
        nonlocal reads
        reads += 1
        view = await original(thread)
        await probe.pause({2: 'precommit_read', 3: 'dispatch_read'}.get(reads, ''))
        return view
    peer.get_thread = get_thread


@pytest.mark.asyncio
@pytest.mark.parametrize('pause_at', ['decision', 'generation', 'auxiliary', 'precommit_read', 'dispatch_read'])
async def test_revoked_assessment_still_applies_its_selected_prefix(tmp_path, pause_at):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        await clock.advance(2)
        probe = ProposalProbe(pause_at, 'Business #42', 's1')
        consumer, peer = rt.consumer, rt.consumer.peer
        consumer.jev = consumer.titles = consumer.auxiliary = probe
        pause_read(peer, probe)
        old = peer.names[TARGET]
        assert consumer.submit(Event(TARGET, 'assistant_message', 'fenced', consumer.generations[TARGET],
                                     'Synthetic topic', session_id='sid', turn_id='turn'))
        await asyncio.wait_for(probe.entered.wait(), 2)
        await rt.observe(external(20, old.name, 'human'), None)
        await settle()
        probe.release.set()
        await consumer.drain()
        await clock.advance(max(2, consumer._rename_due(TARGET) - clock()))
        # A native commit before the external observation is not rolled back;
        # an observation before commit must prevent it entirely.
        assert probe.commits == ([probe.proposal] if pause_at == 'dispatch_read' else [])
        assert bot.writes[-1][2] == '[待执行] Business #42'
        assert all('approved new topic' not in name for _, _, name in bot.writes)
        assert peer.names[TARGET].external and not peer.business_projection_allowed(TARGET)
        assert not consumer.rename_pending


class RecordingDiscord(DiscordPeer):
    """Only replace SDK transport lookup, retaining the real facade methods/hooks."""
    def __init__(self):
        super().__init__(None)
        self.writes = []
        async def edit(*, name):
            self.writes.append(name)
            self.channel.name = name
        self.channel = SimpleNamespace(id=123, guild=SimpleNamespace(id='g', me=object()), parent_id='p',
            name='Business [42]', type=SimpleNamespace(value=11), locked=False, archived=False,
            permissions_for=lambda _: SimpleNamespace(manage_threads=True), parent=None, edit=edit)

    async def _thread(self, thread):
        assert thread == '123'
        return self.channel


@pytest.mark.asyncio
@pytest.mark.parametrize('pause_at', ['decision', 'generation', 'auxiliary', 'precommit_read', 'dispatch_read'])
async def test_discord_inflight_business_assessment_remains_permissive(setup, pause_at):
    store, _, scope = setup
    peer = RecordingDiscord()
    probe = ProposalProbe(pause_at, 'Business [42]', 's0')
    consumer = Consumer(vocabulary(), peer, probe, store, {'123': scope}, titles=probe, auxiliary=probe,
                        coalesce=0)
    pause_read(peer, probe)
    await consumer.start()
    try:
        generation = consumer.new_work('123')
        assert consumer.submit(Event('123', 'assistant_message', 'discord', generation,
                                     'Synthetic topic', session_id='sid', turn_id='turn'))
        await asyncio.wait_for(probe.entered.wait(), 2)
        assert peer.business_projection_token('123') is None
        assert peer.business_projection_valid('123', object()) is True
        # Discord's equal-name observation remains the same old GET/native test,
        # not Telegram's actor/service-lineage ownership restriction.
        peer.channel.name = (' ' + peer.channel.name).strip()
        probe.release.set()
        await consumer.drain()
        assert probe.commits == [probe.proposal]
        assert peer.writes == ['[done] ' + probe.proposal]
        assert store.business_matches('123', probe.proposal) is True
        assert consumer._rename_policy('123') == (600, 2)
        assert not consumer.rename_pending
    finally:
        probe.release.set()
        await consumer.aclose()


@pytest.mark.asyncio
async def test_deferred_dispatch_drops_revoked_token_without_ingress_pending_replacement(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        await rt.observe(update(), None)
        await admitted(rt)
        consumer, peer = rt.consumer, rt.consumer.peer
        event = Event(TARGET, 'user_message', 'approved', consumer.generations[TARGET], '')
        prefix = next(p for p in rt.config.prefixes if p.display == '[待执行]')
        consumer._set_status(event, prefix)
        await consumer._rename(event, rt.config, prefix, base='Approved business #42',
                               expected=peer.names[TARGET].name)
        pending = consumer.rename_pending[TARGET]
        peer.observe_name(TARGET, peer.names[TARGET].name)  # No Runtime pending rewrite.
        assert not peer.business_projection_valid(TARGET, pending.business_token)
        await clock.advance(2)
        assert bot.writes[-1][2] == '[待执行] Business #42'
        assert all('Approved business' not in name for _, _, name in bot.writes)
        assert not consumer.rename_pending


@pytest.mark.asyncio
async def test_lineage_token_survives_own_prefix_but_not_forget_bootstrap(tmp_path):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        await seed(rt)
        peer = rt.consumer.peer
        token = peer.business_projection_token(TARGET)
        await peer.rename(TARGET, '[执行中] Business #42')
        assert peer.business_projection_valid(TARGET, token)
        peer.forget(TARGET)
        peer.observe_name(TARGET, 'Business #42', created=True)
        assert peer.business_projection_allowed(TARGET)
        assert not peer.business_projection_valid(TARGET, token)


@pytest.mark.asyncio
@pytest.mark.parametrize('created', [False, True])
async def test_forgotten_echo_is_ignored_but_fresh_service_bootstraps(tmp_path, created):
    async with runtime_at(tmp_path) as (rt, bot, clock):
        from test_telegram_echo import own_echo
        await seed(rt)
        rt._forget_scope(TARGET)
        await rt.observe(own_echo(20, 'Retired own name'), None)
        assert not rt.service_versions and not rt.consumer.peer.uncertain
        await rt.observe(update(1, name='Fresh baseline', created=created), None)
        assert rt.consumer.peer.names[TARGET].name == 'Fresh baseline'
        assert rt.consumer.peer.names[TARGET].external is not created
        # Unknown own writes still park a live known (even unenrolled) target.
        await rt.observe(own_echo(21, 'Unknown native own write'), None)
        assert rt.consumer.peer.uncertain_reason(TARGET) == 'own_echo_unknown'
        assert TARGET in rt.service_versions
