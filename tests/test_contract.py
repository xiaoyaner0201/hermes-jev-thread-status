import pytest
from thread_status.config import parse, load
from thread_status.titles import strip_prefixes, render_title


def test_defaults():
    c = parse({})
    assert not any(c.enabled.values())
    assert c.route('user_message').candidates == ()
    p = parse({'prefixes': [{'display': '[x]', 'description': 'd'}]}).prefixes[0]
    assert p.commands == () and not p.auto_close
    assert all(x == 'off' for x in p.triggers.values())


def test_approved():
    c = load('examples/discord.yaml')
    paused = c.prefixes[0]
    assert paused.commands == ('/stop',)
    assert all(x == 'off' for x in paused.triggers.values())
    assert c.route('command', '/stop').direct == paused
    for command in ('/stop arg', '/stopwatch', '/help'):
        assert c.route('command', command).direct is None
        assert not c.route('command', command).candidates
    assert c.route('user_message').direct == c.prefixes[1]
    allowed = tuple(p for p in c.prefixes if p.triggers['assistant_message'] == 'jev')
    assert c.route('assistant_message').candidates == allowed
    assert c.route('tool_message').direct is None
    assert c.prompt == load('examples/discord.yaml').prompt


def test_first_match_and_global_off():
    p = {'display': '[a]', 'description': 'a', 'triggers': {'user_message': 'direct', 'command_list': ['/x']}}
    q = {**p, 'display': '[b]'}
    c = parse({'triggers': {'user_message': True}, 'prefixes': [p, q]})
    assert c.route('user_message').direct.display == '[a]'
    c = parse({'prefixes': [p, q]})
    assert c.route('user_message').direct is None
    assert c.route('command', '/x').direct.display == '[a]'


@pytest.mark.parametrize('value', [True, -1, 1.5, '180', None])
def test_invalid_delay(value):
    with pytest.raises(ValueError):
        parse({'prefixes': [{'display': '[x]', 'description': 'd', 'auto_close': True,
                             'auto_close_delay_seconds': value}]})


@pytest.mark.parametrize('bad', [
    {'triggers': {'user_message': 1}}, {'triggers': {'unknown': False}},
    {'prefixes': {}}, {'prefixes': [{'display': '', 'description': 'x'}]},
    {'prefixes': [{'display': '[x]', 'description': 1}]},
    {'prefixes': [{'display': '[x]', 'description': 'x', 'triggers': {'user_message': True}}]},
    {'prefixes': [{'display': '[x]', 'description': 'x', 'triggers': {'command_list': '/stop'}}]},
    {'prefixes': [{'display': '[x]', 'description': 'x', 'auto_close': 'true'}]},
    {'prefixes': [{'display': '[x]', 'description': 'x', 'auto_close': True}]},
    {'closure': {}},
])
def test_strict(bad):
    with pytest.raises(ValueError):
        parse(bad)


def test_yaml_modes_duplicates_and_host_loader_unchanged(tmp_path):
    import yaml
    path = tmp_path / 'vocab.yaml'
    path.write_text('triggers: {user_message: true}\nprefixes:\n  - display: "[x]"\n    description: "description"\n    triggers: {user_message: off}\n')
    assert load(path).prefixes[0].triggers['user_message'] == 'off'
    assert yaml.safe_load('x: off')['x'] is False  # Host global loader was not modified.
    path.write_text('triggers: {}\ntriggers: {}\n')
    with pytest.raises(ValueError):
        load(path)
    path.write_text('1: invalid\n')
    with pytest.raises(ValueError):
        load(path)


def test_titles():
    prefixes = ('[a+]', '[🛠️执行]', '[old]')
    assert strip_prefixes('[a+] [old] [a+] [编号42] 业务 [a+]', prefixes) == '[编号42] 业务 [a+]'
    assert strip_prefixes('[aaa] 业务', prefixes) == '[aaa] 业务'
    title = render_title('[old] [编号] 人工改名', '[🛠️执行]', prefixes)
    assert title == '[🛠️执行] [编号] 人工改名'
    assert render_title(title, '[🛠️执行]', prefixes) == title
    assert render_title('[old]', '[a+]', prefixes) is None
    long = render_title('😀' * 150, '[a+]', prefixes)
    assert len(long.encode('utf-16-le')) // 2 <= 100
