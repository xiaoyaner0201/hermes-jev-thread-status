"""F6 counterexample: output-cap tool recovery retries before the no-tools validator."""
from copy import deepcopy
import httpx
import pytest
import test_cache_parity_fork
from test_cache_parity_fork import bound, state
from thread_status.native_titles import NativeRouteUnavailable  # noqa: F401 (preserved review import)
live=test_cache_parity_fork.live

@pytest.mark.asyncio
@pytest.mark.parametrize('repeat',[False,True])
async def test_truncated_tool_output_must_fail_without_model_recovery(live, monkeypatch, repeat):
    parent,titles,captured,response,*_=live
    from agent.background_review import build_cache_parity_fork
    from tools.registry import registry
    parent.tools=registry.get_definitions({'terminal'},quiet=True)
    parent.valid_tool_names={'terminal'}
    forks,dispatches,auxiliary=[],[],[]
    def build(agent,task_cfg=None,*,max_iterations,write_origin='background_review'):
        result=build_cache_parity_fork(agent,task_cfg,max_iterations=max_iterations,write_origin=write_origin)
        forks.append(result[0])
        return result
    monkeypatch.setattr('agent.background_review.build_cache_parity_fork',build)
    # Recreate CacheFork after installing the observing real-builder wrapper.
    from thread_status.native_titles import NativeTitles
    titles=NativeTitles(titles.db,None,titles.home)
    monkeypatch.setattr(registry,'dispatch',lambda *a,**k:dispatches.append(True))
    monkeypatch.setattr('agent.auxiliary_client.call_llm',lambda *a,**k:auxiliary.append(True))
    original=httpx.Client.send
    response['tool']=True
    def send(client,request,**kwargs):
        truncated=response['tool']
        result=original(client,request,**kwargs)
        if request.method=='POST' and truncated:
            result.read()
            result._content=result.content.replace(b'"finish_reason": "tool_calls"',b'"finish_reason": "length"')
            response['tool']=repeat
        return result
    monkeypatch.setattr(httpx.Client,'send',send)
    before=deepcopy(parent._session_messages)
    with bound(live) as context:
        try:
            outcome=await titles.generate('sid',None,state(),context)
        except (ValueError,TimeoutError) as exc:
            outcome=type(exc).__name__
    assert not dispatches and not auxiliary and len(forks)==1
    assert parent._session_messages==before
    assert forks[0].max_iterations==1 and not forks[0].compression_enabled
    assert all(url=='https://bound.invalid/v1/chat/completions' for url,_,_ in captured)
    assert all(body['messages']==captured[0][1]['messages'] for _,body,_ in captured)
    assert all(headers['authorization']=='Bearer SYNTHETIC' for _,_,headers in captured)
    print('SYNTHETIC truncation:', 'repeated' if repeat else 'then valid JSON',
          'requests=',len(captured),'outcome=',outcome,
          'output_caps=',[body.get('max_tokens') for _,body,_ in captured],
          'tool_dispatches=',len(dispatches),'auxiliary_calls=',len(auxiliary),
          'same_bound_prefix_auth=True; max_iterations=1')
    if len(captured)!=1:
        pytest.fail('Truncated tool output triggered %s model requests despite no-output-recovery contract'%len(captured),pytrace=False)
    if outcome=='Business [42] new topic':
        pytest.fail('Truncated tool output recovered into title success',pytrace=False)
