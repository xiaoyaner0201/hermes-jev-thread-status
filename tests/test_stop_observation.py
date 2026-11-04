"""A pre-handler canonical stop observation is not a confirmed interruption."""
import pytest

from test_dynamic_enrollment import KEY, SOURCE, admit, runtime_at, settle
from thread_status.config import parse


@pytest.mark.asyncio
@pytest.mark.parametrize('enrolled', [False, True])
@pytest.mark.parametrize('alias', ['stop', 'halt'])
async def test_canonical_stop_never_selects_precommand_status(tmp_path, monkeypatch, enrolled, alias):
    async with runtime_at(tmp_path) as (rt, peer, _):
        if enrolled:
            admit(rt)
            await settle(rt)
        literal = '/' + alias + ' special'
        cfg = parse({'prefixes': [{'display': '[attempt]', 'description': 'not an effect',
                                 'triggers': {'command_list': [literal]}}]})
        rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
        monkeypatch.setattr(rt, '_command_source', lambda key: {
            **SOURCE, 'message_id': '11', 'command': literal})
        before = list(peer.patches)
        generation = rt.consumer.generations.get('123', 0)
        rt.command(platform='discord', session_key=KEY, command='stop', alias_used=alias,
                   args_raw='special', surface='gateway')
        await settle(rt)
        assert '123' in rt.consumer.scopes
        assert peer.patches == before
        assert rt.consumer.current_status.get('123') == ('[执行中]' if enrolled else None)
        assert rt.consumer.generations['123'] > generation
        assert '123' in rt.consumer.stopped
        assert not rt.store.candidates()
