"""Rename-only calibration; all provider responses and title peers are synthetic."""
import httpx
import pytest

from thread_status.config import parse
from thread_status.engine import Consumer
from thread_status.jev import DecisionError, JevClient, payload, validate_result
from test_jev import C, synthetic_result
from test_tail_titles import Titles, event, vocabulary


def naming_result(probability, confidence=.99):
    response = synthetic_result(confidence=confidence)
    response['answers']['rename'] = {'type': 'noul', 'noul': probability}
    return response


@pytest.mark.parametrize('probability,expected', [(.72, True), (.69, False), (.7, True)])
def test_rename_threshold_is_inclusive(probability, expected):
    request = payload(parse({'auto_title': True}), (), {'title_requested': True})
    assert validate_result(naming_result(probability), request).rename is expected


def test_rename_cutoff_does_not_lower_status_or_closure_thresholds():
    cfg = parse({'auto_title': True})
    request = payload(cfg, C.prefixes, {'title_requested': True})
    response = naming_result(.72, confidence=.89)
    for question in ('complete', 'close'):
        response['answers'][question]['noul'] = .89
    with pytest.raises(DecisionError, match='missing_or_low_confidence'):
        validate_result(response, request)
    decision = validate_result(response, request, allow_ambiguous=True)
    assert decision.ambiguous and decision.choice == 'NO_CHANGE'
    assert not decision.complete and not decision.close
    assert decision.rename
    response['answers']['status']['confidence'] = .9
    for question in ('complete', 'close'):
        response['answers'][question]['noul'] = .9
    decision = validate_result(response, request)
    assert not decision.ambiguous and decision.choice == 's0'
    assert decision.complete and decision.close and decision.rename


@pytest.mark.parametrize('threshold,probability,expected_rename', [(.8, .69, False), (.95, .72, True)])
def test_public_threshold_argument_still_controls_only_status_and_closure(threshold, probability, expected_rename):
    request = payload(parse({'auto_title': True}), C.prefixes, {'title_requested': True})
    response = naming_result(probability, confidence=threshold)
    for question in ('complete', 'close'):
        response['answers'][question]['noul'] = threshold
    decision = validate_result(response, request, threshold)
    assert not decision.ambiguous and decision.choice == 's0'
    assert decision.complete and decision.close
    assert decision.rename is expected_rename


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['clear', 'ambiguous', 'combined'])
@pytest.mark.parametrize('probability,generations', [(.72, 1), (.69, 0)])
async def test_tail_rename_probability_gates_one_generation(setup, route, probability, generations):
    store, peer, scope = setup
    titles = Titles()
    store.project_business('123', titles.title)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=naming_result(probability, .99 if route == 'clear' else .89))

    class Auxiliary:
        def __init__(self):
            self.calls = []

        async def assess(self, session, state, context, candidates, rename):
            self.calls.append(rename)
            return 's0', titles.proposal if rename else None

    auxiliary = Auxiliary() if route == 'combined' else None
    judge = JevClient('SYNTHETIC-NOT-A-CREDENTIAL', transport=httpx.MockTransport(respond))
    consumer = Consumer(vocabulary(), peer, judge, store, {'123': scope}, titles=titles,
                        auxiliary=auxiliary, coalesce=0)
    if route == 'ambiguous':
        consumer.auxiliary = None
    await consumer.start()
    try:
        generation = consumer.new_work('123')
        consumer.submit(event('assistant_message', 'one', generation, 'new business topic'))
        await consumer.drain()
        assert len(requests) == 1
        combined_generations = sum(auxiliary.calls) if auxiliary else 0
        assert len(titles.calls) + combined_generations == generations
        assert len(titles.writes) == generations
        assert store.business_matches('123', titles.title) is True
        expected_name = titles.title if route == 'ambiguous' else '[done] ' + titles.title
        assert peer.view.name == expected_name
        if auxiliary:
            assert auxiliary.calls == [bool(generations)]
    finally:
        await consumer.aclose()
        await judge.aclose()
