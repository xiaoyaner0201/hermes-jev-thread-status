"""Pinned host internals, not a public plugin API. No label-resolved fallback."""
import asyncio
from contextlib import suppress
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
import inspect
import threading
import time

from .context_hooks import bound_fork_parent

FORK_TIMEOUT = 20.
JOIN_TIMEOUT = .25
POLL_INTERVAL = .01
FORK_VALID = ContextVar('thread_status_fork_valid', default=lambda: True)
_CACHE_POLICY_ATTRS = ('_use_prompt_caching', '_use_native_cache_layout', '_cache_ttl', '_cache_disabled')


class NativeRouteUnavailable(ValueError):
    """No proven live parent / compatible host-owned bound fork."""


def host_seams():
    """Fail closed on missing or changed internal ABIs, before accepting evidence."""
    from agent.background_review import (
        build_cache_parity_fork, _snapshot_review_usage, _record_review_usage_to_parent,
    )
    from agent.side_question import trim_snapshot_for_fork
    from agent.interrupt_compat import request_hard_interrupt
    from hermes_cli.plugins import set_thread_tool_whitelist, clear_thread_tool_whitelist
    from run_agent import AIAgent
    from agent.turn_tool_validation import validate_tool_calls
    from agent.chat_completion_helpers import handle_max_iterations
    from agent.chat_completion_helpers import interruptible_api_call, interruptible_streaming_api_call
    from agent.turn_truncation import normalize_response_for_agent
    from agent.turn_api_call import handle_api_interrupt
    from agent.conversation_loop import _run_api_retry_loop
    from agent.turn_usage import record_response_usage
    from agent.agent_init import _SESSION_STATE, _init_prompt_cache_config
    from agent.system_prompt import reconstruct_static_prefix
    from agent.turn_request_assembly import assemble_api_request
    from agent.conversation_loop import _redecorate_prompt_cache_for_provider
    # These are instance attributes, not AIAgent class attributes. Check the
    # initializer and actual readers/writers without constructing an agent or
    # reading config. Literal getattr names count; comments/docstrings do not.
    if not {'_cached_system_prompt', '_cached_system_prompt_static'} <= _SESSION_STATE.keys():
        raise ValueError('native_fork_host_abi_unavailable')
    for fn, names in (
        (reconstruct_static_prefix, ('_cached_system_prompt', '_cached_system_prompt_static',
                                    '_static_rebuild_failed_for', '_use_prompt_caching')),
        (_init_prompt_cache_config, _CACHE_POLICY_ATTRS),
        (assemble_api_request, ('_cached_system_prompt_static', '_use_prompt_caching',
                                '_use_native_cache_layout', '_cache_ttl')),
        (_redecorate_prompt_cache_for_provider, ('_cached_system_prompt_static', '_use_prompt_caching',
                                                 '_use_native_cache_layout', '_cache_ttl')),
    ):
        code = fn.__code__
        refs = set(code.co_names) | {v for v in code.co_consts[1:] if type(v) is str}
        if not set(names) <= refs:
            raise ValueError('native_fork_host_abi_unavailable')
    functions = (
        (build_cache_parity_fork, ('agent', 'task_cfg', 'max_iterations', 'write_origin')),
        (trim_snapshot_for_fork, ('history',)),
        (request_hard_interrupt, ('agent', 'message', 'tool_reason')),
        (set_thread_tool_whitelist, ('allowed', 'deny_msg_fmt')),
        (clear_thread_tool_whitelist, ()),
        (_snapshot_review_usage, ('review_agent',)),
        (_record_review_usage_to_parent, ('parent_agent', 'usage')),
        (AIAgent._current_main_runtime, ('self',)),
        (AIAgent.run_conversation, ('self', 'user_message', 'conversation_history')),
        (AIAgent.shutdown_memory_provider, ('self',)),
        (AIAgent.close, ('self',)),
        (AIAgent._create_request_openai_client, ('self', 'reason', 'api_kwargs')),
        (AIAgent._create_request_anthropic_client, ('self', 'reason')),
        (AIAgent._compress_context, ('self', 'messages', 'system_message')),
        (AIAgent._handle_max_iterations, ('self',)),
        (AIAgent._interruptible_api_call, ('self',)),
        (AIAgent._interruptible_streaming_api_call, ('self',)),
        (interruptible_api_call, ('agent', 'api_kwargs')),
        (interruptible_streaming_api_call, ('agent', 'api_kwargs', 'on_first_delta')),
        (normalize_response_for_agent, ('agent', 'response')),
        (record_response_usage, ('agent', 'response', 'messages', 'api_call_count', 'api_duration',
                                 'compression_attempts', 'max_compression_attempts')),
        (_run_api_retry_loop, ('agent', 's')),
        (handle_api_interrupt, ('agent', '_retry', 'thinking_spinner', 'messages',
                                'conversation_history', 'api_start_time', 'interrupted', 'final_response')),
        (handle_max_iterations, ('agent', 'messages', 'api_call_count')),
        (validate_tool_calls, ('agent', 'assistant_message', 'finish_reason', 'messages',
                               'conversation_history', 'api_call_count', 'effective_task_id')),
    )
    for fn, names in functions:
        if not callable(fn):
            raise ValueError('native_fork_host_abi_unavailable')
        params = inspect.signature(fn).parameters
        if any(name not in params or params[name].kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
               for name in names):
            raise ValueError('native_fork_host_abi_unavailable')
        # Reject new required arguments as well as removed/renamed arguments.
        inspect.signature(fn).bind(**dict.fromkeys(names))
    return tuple(fn for fn, _ in functions[:7])


def _route(parent):
    # Select only non-secret route identity; credentials stay inside the host builder.
    runtime = parent._current_main_runtime()
    return tuple(runtime.get(k) or None for k in ('provider', 'base_url', 'api_mode', 'model'))


def _no_compaction(*args, **kwargs):
    raise NativeRouteUnavailable('native_fork_compaction_forbidden')


def _inherit_system_cache_layout(parent, fork):
    """Repair bf4cf32's builder gap without rebuilding any prompt tier."""
    missing = object()
    prompt = getattr(parent, '_cached_system_prompt', missing)
    static = getattr(parent, '_cached_system_prompt_static', missing)
    policy = {name: getattr(parent, name, missing) for name in _CACHE_POLICY_ATTRS}
    if (not isinstance(prompt, str) or not prompt
            or getattr(fork, '_cached_system_prompt', missing) != prompt
            or not (static is None or isinstance(static, str) and prompt.startswith(static))
            or any(value is missing for value in policy.values())):
        raise NativeRouteUnavailable('native_fork_system_cache_layout_unproven')
    fork._cached_system_prompt_static = static
    # None (and the valid empty prefix) is a layout choice too. Copying only
    # static lets reconstruct_static_prefix build a different tier later. Pin
    # its per-prompt skip memo on the FORK, regardless of the parent's memo.
    fork._static_rebuild_failed_for = prompt
    # Both native and Chat/Responses planners use these policy flags and TTL.
    # Constructor config rereads must not move/disable the parent's markers.
    for name, value in policy.items():
        setattr(fork, name, value)


class _OutputGate:
    """Reject completed model output before the host's response-recovery ladder."""
    def __init__(self, fork):
        self.rejected = False
        for name in ('_interruptible_api_call', '_interruptible_streaming_api_call'):
            setattr(fork, name, self.wrap(fork, getattr(fork, name)))

    def wrap(self, fork, call):
        def guarded(*args, **kwargs):
            if self.rejected:
                raise InterruptedError('native_fork_output_forbidden')
            # Transport exceptions pass through unchanged: a failed transport is
            # not model output, and same-route transport retries remain allowed.
            started = time.monotonic()
            response = call(*args, **kwargs)
            from agent.turn_truncation import normalize_response_for_agent
            try:
                normalized = normalize_response_for_agent(fork, response)
                forbidden = (normalized.tool_calls or normalized.finish_reason in {
                    'length', 'incomplete', 'max_tokens', 'max_output_tokens',
                    'tool_calls', 'function_call',
                } or getattr(response, 'status', None) == 'incomplete'
                    or getattr(response, 'stop_reason', None) == 'max_tokens')
            except Exception:
                forbidden = True  # Unparseable output is not permission to regenerate.
            if forbidden:
                self.rejected = True
                # The early exit skips check_api_response's usage fold. Preserve
                # real reported usage through the host accountant, never by
                # accepting the output or allowing its recovery ladder to run.
                from agent.turn_usage import record_response_usage
                with suppress(Exception):
                    record_response_usage(fork, response, messages=fork._session_messages,
                                          api_call_count=1, api_duration=time.monotonic() - started,
                                          compression_attempts=0, max_compression_attempts=0)
                # The pinned retry loop handles this as a terminal interrupt, not
                # a provider exception eligible for retry/output-cap recovery.
                raise InterruptedError('native_fork_output_forbidden')
            return response
        return guarded


def _bound_iteration(fork):
    from agent.context_compressor import ContextCompressor
    compressor = fork.context_compressor
    if type(compressor) is not ContextCompressor:
        raise NativeRouteUnavailable('native_fork_context_engine_unproven')
    # Normal threshold/idle gates, server-side compaction and post-turn micro
    # summaries are not part of this operation. Overflow/recovery callers may
    # bypass compression_enabled: block both facade and engine, not just a flag.
    fork.compression_enabled = False
    fork.max_compression_attempts = 0
    fork.compression_idle_compact_after_seconds = 0
    fork.codex_responses_native_compaction = False
    fork._compress_context = _no_compaction
    # A one-iteration loop still makes a budget-exhaustion summary request after
    # an invalid/tool response unless this separate finalizer entrance is fenced.
    fork._handle_max_iterations = _no_compaction
    compressor.compress = _no_compaction
    compressor._micro_compact_enabled = False
    return _OutputGate(fork)


@dataclass
class _Run:
    done: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    lock: object = field(default_factory=threading.Lock)
    fork: object = None
    thread: object = None
    result: object = None
    error: object = None
    interrupt_sent: bool = False

    def cancel(self, interrupt):
        with self.lock:
            self.cancelled.set()
            if self.fork is None or self.interrupt_sent:
                return
            self.interrupt_sent = True
            fork = self.fork
        # Some abort hooks block. Never execute them on the gateway event loop.
        def stop():
            with suppress(Exception):
                interrupt(fork, 'thread status fork cancelled', tool_reason='thread_status_title')
        threading.Thread(target=stop, daemon=True, name='thread-status-title-interrupt').start()


class CacheFork:
    def __init__(self, home):
        self.home = home
        self.seams = None
        self.available = False
        try:
            self.seams = host_seams()
            self.available = True
        except Exception:
            pass
        self.runs = {}
        self.closed = False

    def cancel(self, session):
        run = self.runs.get(session)
        if run:
            run.cancel(self.seams[2])

    def close(self):
        self.closed = True
        for session in tuple(self.runs):
            self.cancel(session)

    async def _join(self, run):
        deadline = asyncio.get_running_loop().time() + JOIN_TIMEOUT
        while run.thread.is_alive() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
        run.thread.join(timeout=0)
        # A non-cooperative host/transport cannot be killed by Python. Keep its
        # session slot occupied until actual teardown, never overlap a successor.

    async def aclose(self):
        self.close()
        await asyncio.gather(*(self._join(run) for run in tuple(self.runs.values())))

    async def complete(self, session, prompt):
        valid = FORK_VALID.get()
        if self.closed or not valid() or not self.available or bound_fork_parent(self.home, session) is None:
            raise NativeRouteUnavailable('native_bound_route_unavailable')
        previous = self.runs.get(session)
        if previous and not previous.done.is_set():
            raise NativeRouteUnavailable('native_fork_inflight')
        run = _Run()
        self.runs[session] = run
        context = copy_context()
        run.thread = threading.Thread(target=lambda: context.run(self._worker, session, prompt, run),
                                      daemon=True, name='thread-status-title-fork')
        run.thread.start()
        try:
            async with asyncio.timeout(FORK_TIMEOUT):
                while not run.done.is_set():
                    if run.cancelled.is_set() or self.closed or not valid():
                        raise NativeRouteUnavailable('native_fork_cancelled')
                    await asyncio.sleep(POLL_INTERVAL)
            if run.cancelled.is_set() or self.closed or not valid():
                raise NativeRouteUnavailable('native_fork_cancelled')
            if run.error:
                # Do not propagate host exceptions containing request/credential details.
                raise NativeRouteUnavailable('native_fork_failed')
            return run.result
        finally:
            if not run.done.is_set():
                run.cancel(self.seams[2])
            await self._join(run)
            if run.done.is_set() and self.runs.get(session) is run:
                self.runs.pop(session, None)

    def _worker(self, session, prompt, run):
        build, trim, interrupt, whitelist, clear, usage, record = self.seams
        fork = parent = None
        try:
            bound = bound_fork_parent(self.home, session)
            valid = FORK_VALID.get()
            if bound is None or run.cancelled.is_set() or self.closed or not valid():
                return
            parent, history = bound
            # AIAgent.__init__ binds its fresh physical ID in the worker Context.
            # Keep the validated triggering authority separate from fork context.
            authority = copy_context()
            route = _route(parent)
            if not all(type(v) is str and v and v != 'auto' for v in route) or route[0] == 'moa':
                raise NativeRouteUnavailable('native_bound_route_unavailable')
            fork, _, routed = build(parent, {}, max_iterations=1, write_origin='thread_status_title')
            with run.lock:
                run.fork = fork
            if run.cancelled.is_set() or self.closed or not valid():
                run.cancel(interrupt)
                return
            if (routed or _route(fork) != route or _route(parent) != route
                    or authority.run(bound_fork_parent, self.home, session) is None
                    or not getattr(fork, '_persist_disabled', False)
                    or getattr(fork, '_session_db', None) is not None):
                raise NativeRouteUnavailable('native_bound_route_unavailable')
            from .fork_transport import bind_transport
            bind_transport(parent, fork)
            _inherit_system_cache_layout(parent, fork)
            output_gate = _bound_iteration(fork)
            # No model/provider fallback even if future host constructors inherit one.
            fork._fallback_chain = []
            fork._fallback_model = None
            # bf4cf32's executor spawns tool threads WITHOUT propagating the
            # thread-local whitelist. Its pre-dispatch validator must accept NO
            # tool names as a second fail-closed gate. Advertised tools[] stays
            # byte-identical; this is not a prompt/cache-surface change.
            fork.valid_tool_names = set()
            whitelist(set(), deny_msg_fmt='Title fork denied tool: {tool_name}. Return JSON without tools.')
            result = fork.run_conversation(user_message=prompt, conversation_history=trim(history))
            # Interrupt finalization can return streamed partial text, even valid
            # JSON. A rejected output must never become a successful title.
            if output_gate.rejected or not result or result.get('failed') or result.get('error'):
                raise NativeRouteUnavailable('native_fork_failed')
            if not run.cancelled.is_set():
                run.result = (result or {}).get('final_response', '')
        except Exception:
            run.error = True
        finally:
            with suppress(Exception):
                clear()
            if fork is not None:
                with suppress(Exception):
                    record(parent, usage(fork))
                # close() also releases session-scoped browser/VM state. The fork
                # owned none: sever the shared ID AFTER usage/cache accounting.
                fork.session_id = ''
                for step in (fork.shutdown_memory_provider, fork.close):
                    with suppress(Exception):
                        step()
            run.done.set()
