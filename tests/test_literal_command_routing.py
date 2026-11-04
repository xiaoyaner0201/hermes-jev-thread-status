"""Literal pre_command arguments differ from argument-less effect labels."""
import pytest

from test_dynamic_enrollment import KEY, SOURCE, runtime_at, settle
from test_host_hook_probes import event, host_runner
from thread_status.closure import Enrollment
from thread_status.config import parse


@pytest.mark.asyncio
@pytest.mark.parametrize('enrolled', [False, True])
@pytest.mark.parametrize('args,status', [('', '[bare]'), ('   ', '[bare]'),
                                       ('  special  ', '[first]'), ('other', None)])
async def test_literal_empty_and_nonempty_first_match(tmp_path, monkeypatch, enrolled, args, status):
    async with runtime_at(tmp_path) as (rt, peer, _):
        cfg = parse({'prefixes': [
            {'display': '[first]', 'description': 'qualified first', 'triggers': {'command_list': ['/reset special']}},
            {'display': '[second]', 'description': 'duplicate', 'triggers': {'command_list': ['/reset special']}},
            {'display': '[bare]', 'description': 'bare', 'triggers': {'command_list': ['/reset']}}]})
        rt.config = rt.consumer.config = rt.consumer.closure.config = cfg
        assert cfg.canonical_command('/reset') == ('', True)
        if enrolled:
            assert rt.consumer.enroll(Enrollment('123', '456', '789', '123', 'task', True))
            rt.sessions[KEY] = '123'
        monkeypatch.setattr(rt, '_command_source', lambda key: {
            **SOURCE, 'message_id': '10', 'command': '/reset ' + args})
        rt.command(platform='discord', session_key=KEY, command='new', alias_used='reset',
                   args_raw=args, surface='gateway')
        await settle(rt)
        assert rt.consumer.current_status.get('123') == status
        assert peer.patches == ([{'name': status + ' Synthetic Business'}] if status else [])
        assert bool(rt.consumer.scopes) is (enrolled or status is not None)


@pytest.mark.asyncio
async def test_quick_stop_with_literal_args_can_enroll_but_not_select_status(tmp_path, monkeypatch):
    async with runtime_at(tmp_path) as (rt, peer, _):
        import hermes_cli.plugins as plugins
        monkeypatch.setattr(plugins, 'fire_pre_command_hook', rt.command)
        monkeypatch.setattr(rt, '_command_source', lambda key: {
            **SOURCE, 'message_id': '10', 'command': '/halt special'})
        runner = host_runner(KEY)
        runner.config = {'quick_commands': {'halt': {'type': 'alias', 'target': '/stop'}}}
        await runner._hm_resolve_command(event('/halt special'), event().source, KEY)
        await settle(rt)
        assert '123' in rt.consumer.scopes
        assert not peer.patches and not rt.consumer.current_status
        assert '123' in rt.consumer.stopped
