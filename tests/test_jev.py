"""All HTTP responses below are LABELLED SYNTHETIC provider fixtures, not captures."""
import asyncio

import json
import pytest
import httpx
from thread_status.config import parse
from thread_status.jev import JevClient, DecisionError, payload, validate_result, minimize


C = parse({'triggers': {'assistant_message': True}, 'prefixes': [
    {'display': f'[{n}]', 'description': f'state {n}', 'triggers': {'assistant_message': 'jev'}}
    for n in range(4)]})


def synthetic_result(choice='s0', confidence=.99):
    return {'model': 'jev-latest', 'usage': {'input_tokens': 3, 'output_tokens': 4}, 'answers': {
        'status': {'type': 'choice', 'choice': choice, 'confidence': confidence},
        'complete': {'type': 'noul', 'noul': .99}, 'close': {'type': 'noul', 'noul': .98}}}


def test_all_candidates_and_separate_questions():
    p = payload(C, C.route('assistant_message').candidates, {'body': 'synthetic'})
    assert set(p['questions']['status']['criteria']) == {'s0', 's1', 's2', 's3', 'NO_CHANGE'}
    assert p['model'] == 'jev-latest'
    assert p['questions']['complete'] != p['questions']['close']
    from thread_status.jev import STATUS_INSTRUCTIONS
    assert p['questions']['status']['instructions'] == STATUS_INSTRUCTIONS
    assert 'Do not claim' not in STATUS_INSTRUCTIONS
    assert all(prefix.display + ': ' + prefix.description in p['questions']['status']['criteria'].values() for prefix in C.prefixes)
    assert validate_result(synthetic_result(), p).choice == 's0'
    assert validate_result(synthetic_result('NO_CHANGE'), p).choice == 'NO_CHANGE'


@pytest.mark.parametrize('mutation', [
    lambda r: r['answers']['status'].update(choice='hacked'),
    lambda r: r['answers']['status'].pop('confidence'),
    lambda r: r['answers']['status'].update(confidence=float('nan')),
    lambda r: r['answers']['status'].update(confidence=float('inf')),
    lambda r: r['answers']['status'].update(confidence=True),
    lambda r: r['answers']['status'].update(confidence=.1),
    lambda r: r['answers']['status'].update(type='text'),
    lambda r: r['answers']['close'].update(noul=True),
    lambda r: r['answers']['complete'].update(noul=2),
    lambda r: r['answers'].pop('complete'),
    lambda r: r.update(success=False),
    lambda r: r.update(model=''),
    lambda r: r['usage'].update(output_tokens=-1),
])
def test_fail_closed(mutation):
    r = synthetic_result()
    mutation(r)
    with pytest.raises(DecisionError):
        validate_result(r, payload(C, C.prefixes, {}))


def test_optional_probabilities_are_not_ignored():
    r = synthetic_result()
    r['answers']['status']['probabilities'] = {'s0': 1}
    with pytest.raises(DecisionError):
        validate_result(r, payload(C, C.prefixes, {}))


def test_minimization():
    data = minimize('Authorization: Bearer abc-secret\na@b.example ' + 'x' * 10000)
    assert data['redacted'] and data['truncated']
    assert 'abc-secret' not in data['text'] and 'a@b.example' not in data['text']
    assert data['redaction_policy']
    assert len(data['text']) <= 8000


@pytest.mark.asyncio
async def test_real_http_peer_reuse_and_bounds():
    requests = []
    connections = []
    async def peer(reader, writer):
        connections.append(1)
        try:
            while True:
                header = await reader.readuntil(b'\r\n\r\n')
                length = int(next(l.split(b':', 1)[1] for l in header.split(b'\r\n') if l.lower().startswith(b'content-length:')))
                requests.append(json.loads(await reader.readexactly(length)))
                body = json.dumps(synthetic_result()).encode()
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()
    server = await asyncio.start_server(peer, '127.0.0.1', 0)
    address = server.sockets[0].getsockname()
    # Fixed production URL routed by explicitly injected synthetic-only transport.
    transport = httpx.AsyncHTTPTransport()
    class SyntheticTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            assert str(request.url) == 'https://api.typesafe.ai/v1/systemone'
            request.url = httpx.URL(f'http://127.0.0.1:{address[1]}/synthetic-jev')
            return await transport.handle_async_request(request)
        async def aclose(self):
            await transport.aclose()
    client = JevClient('SYNTHETIC-NOT-A-CREDENTIAL', transport=SyntheticTransport())
    async with server:
        for _ in range(2):
            d = await client.decide(C, C.prefixes, {'body': 'synthetic'})
            assert d.complete and d.close
        await client.aclose()
    assert len(requests) == 2 and len(connections) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['redirect', 'large', 'duplicate', 'nan', 'timeout'])
async def test_bad_http(kind):
    async def peer(request):
        if kind == 'redirect':
            return httpx.Response(302, headers={'location': 'https://example.invalid'})
        if kind == 'large':
            return httpx.Response(200, content=b'x' * 70000)
        if kind == 'duplicate':
            return httpx.Response(200, content=b'{"answers":{},"answers":{}}')
        if kind == 'nan':
            return httpx.Response(200, content=b'{"x":NaN}')
        raise httpx.ReadTimeout('synthetic')
    client = JevClient('SYNTHETIC', transport=httpx.MockTransport(peer))
    with pytest.raises(DecisionError):
        await client.decide(C, C.prefixes, {})
    await client.aclose()


@pytest.mark.parametrize('value', [True, None, 'yes', float('nan'), 1.1, -.1])
def test_naming_judgment_fail_closed(value):
    cfg = parse({'auto_title': True})
    request = payload(cfg, (), {'title_requested': True})
    response = synthetic_result()
    response['answers']['rename'] = {'type': 'noul', 'noul': value}
    with pytest.raises(DecisionError):
        validate_result(response, request)


def test_naming_positive_threshold_independent_of_completion():
    cfg = parse({'auto_title': True})
    request = payload(cfg, (), {'title_requested': True})
    response = synthetic_result()
    response['answers']['complete']['noul'] = 0
    response['answers']['close']['noul'] = 0
    response['answers']['rename'] = {'type': 'noul', 'noul': .99}
    result = validate_result(response, request)
    assert result.rename and not result.complete and not result.close
    response['answers']['rename']['noul'] = .89
    assert validate_result(response, request).rename
