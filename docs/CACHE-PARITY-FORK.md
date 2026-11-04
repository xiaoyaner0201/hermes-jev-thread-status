# Main-model cache-parity title fork

Host baseline: Hermes Agent v0.22.2 line, commit
bf4cf32dc47f72e937ad8f925a365520c8ef5e74, read-only throughout. It is a
pinned integration with HOST INTERNALS, not a newly available public plugin API
and not a production-readiness or cache-hit claim.

## Decision and scope

Jev decides WHETHER the current business title needs changing; it never writes
the name. Only an accepted rename judgment enables main-model name generation.
A structurally valid but ambiguous Jev status may request a main-model check;
when the same batch needs a title, status and title share that ONE fork rather
than separate calls. Status-only ambiguity requests require title=null.
Clear Jev decisions, direct/command status, and auto_close remain independent.
`auto_title` is still the same strict bool; no new user-facing config keys.

The integration follows agent/side_question.py::_answer_via_fork, but deliberately
omits its one-shot fallback and configuration-based routing. It calls:

    build_cache_parity_fork(parent, {}, max_iterations=1,
                            write_origin='thread_status_title')

The explicit empty task config prevents auxiliary.background_review or
auxiliary.side_question routing. Neither PluginLlm.acomplete nor run_oneshot is
used, even on failure. No provider/model fallback chain is admitted. In the
synthetic test fixtures the parent is custom:parent / codex/synthetic-model; product
code inherits the CURRENT proven parent, not the persisted default or a new
provider label. No real external inference was performed.

## Identity and route authority

context_hooks.py captures a weak AGENT_REF only after its existing exact
profile/home, source, session/turn/task/session-key and admission/scope checks.
The fork uses that same parent, never a DB/body/environment lookup. Before
construction and again before running, it rechecks that exact live agent.
Missing/collected, session/turn/task/key mismatch, persist-disabled, delegated,
child or muted parents fail closed. The worker saves the triggering authority
Context separately: AIAgent construction binds its own fresh physical ID in the
worker Context and must not replace the original authority.

The host builder itself inherits the parent's already-bound runtime and
credential pool; the plugin selects only provider/base_url/api_mode/model from
_current_main_runtime for route comparison. It never accesses an api_key field,
logs credentials, serializes the runtime dict, or constructs its own LLM client.
The client gate additionally compares SDK-owned effective default header maps, default query,
base URL and HTTP client headers in memory, both after construction and on the
actual request-local client. These comparisons return only pass/fail; header
values are not extracted as credentials, logged, hashed, exported, or persisted.
All headers are compared, not just Authorization: proxy keys, x-api-key and
OpenAI organization/project selectors can also select an account. SDK Omit
sentinels compare as omissions, never as strings. Config checks alone are not
the dispatch proof: Anthropic re-reads custom headers for request-local clients.
A routed=True return, changed parent route, or any fork route mismatch rejects
before run_conversation. This intentionally rejects the host's
codex_app_server -> codex_responses downgrade too; it is not silently treated as
parity. The fork must also have _persist_disabled=True and _session_db=None.

## Prefix, instruction and output

At post_llm_call, the actual conversation_history is deep-copied on the hook
thread. Other triggers may snapshot the validated parent's live messages.
Revalidation does not copy the full history again on the gateway loop.
trim_snapshot_for_fork drops only an unresolved tail; the retained history is
replayed verbatim, with no digest or synthetic system message. The cached system
prompt, advertised tools[], reasoning configuration and host cache scope come
from the real parent through the host builder. Exactly ONE user message carries
the task instruction, choices, evidence and strict JSON schema. It never enters
the live parent's messages or transcript.

### System cache boundaries: host builder gap

Identical joined system text is NOT sufficient for Anthropic cache parity. The
pinned host builder (agent/background_review.py:1008-1010) copies
`_cached_system_prompt` and `session_start`, but omits
`_cached_system_prompt_static`. The conversation loop's
`reconstruct_static_prefix` then renders the fork's own narrower stable tier.
The title fork advertises the parent's tools but denies all tool dispatch, so
this reconstruction can produce a shorter matching prefix. The shared cache
planner sends different `[static, volatile]` text blocks and cache_control
breakpoints, despite byte-identical joined text and tools. This is a HOST
BUILDER GAP affecting other same-model cache-parity forks too (background review
and /btw), not a title-instruction defect. Those other callers remain unfixed;
the plugin does not patch the builder, other host modules or the parent.

After the real builder and route/ownership/transport checks, only the detached
title fork receives:

- `_cached_system_prompt_static`: the parent's exact value, including None or
  the valid empty-string prefix. No tier is rendered or inferred by the plugin.
- `_static_rebuild_failed_for`: the inherited full prompt, deliberately pinned
  rather than blindly copying the parent's memo. The pinned host uses equality
  with this value to skip reconstruction. This preserves the parent's existing
  single-block layout even when its static value is None and it has NO memo;
  an empty static string also must not trigger a rebuild.
- `_use_prompt_caching`, `_use_native_cache_layout`, `_cache_ttl` and
  `_cache_disabled`: the parent's cache policy, so constructor config rereads
  cannot disable markers, change their layout or change their TTL. Native,
  Chat Completions and Responses share the host's system-prefix planner; there
  is no separate Chat/Responses static-tier attribute at this pin. Existing
  host-owned cache scope, affinity and explicit prompt_cache_key inheritance
  remain unchanged.

The operation fails closed with NativeRouteUnavailable before inference if the
parent's full prompt is absent, empty or not a string, the fork did not inherit
that exact full string, the static value is missing or neither None nor a str
prefix of that string, or required policy state is missing. It does NOT send a
known-cold substitute or rebuild a prompt. Internal reason:
`native_fork_system_cache_layout_unproven`; the existing worker exposes only
the static `native_fork_failed` failure, without prompt details. No prompt text,
appended-message instruction, tools or parent history is changed.

Why this matters: in a manual probe against an Anthropic-compatible endpoint
with synthetic content, forks that did not inherit the static system tier read
0 cached tokens (3/3) while the parent's next turn read its warm prefix; with the
static tier inherited, forks read 11,772 of 11,775 prompt tokens from cache
(4/4, with and without x-session-id affinity). That probe predates the final
code. The automated suite verifies this path with synthetic HTTP and the real
pinned host/SDK serialization only.

Unlike the minimized Jev payload, this fork replays the parent's full retained
prefix, including whatever content the parent already had. It is an opt-in
same-bound-route operation, not a sanitized digest sent to a separate auxiliary
provider. Existing history is not rewritten/redacted for this call: doing that
would defeat the cache parity this fork exists for. Output still passes strict JSON
key/type/choice checks and existing validate_generated rules before any title
commit/projection: no status prefix, empty/multiline/control/overlong name, or
lost EP/PR/issue/# identifiers or bracketed numbers. Unknown status keeps the
previous status and never grants closure authority.

## Tool denial: pinned-host caveat

The worker installs set_thread_tool_whitelist(set(), deny_msg_fmt=...) and
always clears it in finally. tools[] remains advertised byte-for-byte.

Real execution exposed an additional HOST limitation: bf4cf32's sequential tool
executor uses tools.thread_context.propagate_context_to_thread, which propagates
ContextVars and approval callbacks, but NOT the plugin thread-local whitelist.
The whitelist ALONE is therefore insufficient. The plugin additionally sets
only the detached fork's valid_tool_names to an empty set. The host's
turn_tool_validation.validate_tool_calls then rejects every tool name before
any executor/registry dispatch, without altering advertised tools[]. This is a
second internal coupling, checked at load and exercised by a real tool-call
response with a counting dispatch trap. No host monkeypatch or core edit is
installed. The single-iteration guard bounds the fork to one logical model iteration and blocks the
separate budget-exhaustion summary entrance (_handle_max_iterations).
max_iterations=1 is NOT a wire-attempt bound: by itself it still permits both
that summary and inner response-recovery requests in the pinned host.

The output gate runs before host response recovery. Only this fork's bound
_interruptible_api_call and _interruptible_streaming_api_call are wrapped;
the original host client and send paths remain in use. Before a returned model
response reaches check_api_response, the gate uses the host normalizer to reject
tool-bearing output and length/incomplete/max_tokens/max_output_tokens finishes.
It also checks Responses status=incomplete and Anthropic stop_reason=max_tokens
directly. Unparseable output rejects too. Rejection takes the pinned retry loop's
terminal InterruptedError path, before output-cap boosts, tool-call regeneration
or continuation can build another request. A latched rejection also prevents
interrupt finalization's streamed partial text (even valid JSON) becoming a title.
Reported usage on this early exit is folded once by the host accountant before
the existing parent-usage recording; no transcript is persisted by the fork.

The output gate, not max_iterations, is the no-output-regeneration boundary.
Ordinary positive JSON makes one request. A COMPLETED tool-bearing or truncated
response returned by either facade ends the operation on that response; it
cannot recover into a successful title (the counterexample tests pass).

Known limitation (A/B below; no tool execution,
no route/account change, no auxiliary call, no parent transcript write):
- A: the gate observes only responses the facade RETURNS. The pinned host's
  streaming runner retries inside the facade (HERMES_STREAM_RETRIES, default 2)
  when a stream is malformed or incomplete — e.g. an Anthropic tool_use block
  without message_stop, invalid streamed tool JSON, or max_tokens followed by EOF
  without message_stop. Such a run can spend up to 2 extra same-route requests and
  accept the later valid title JSON. The bad-JSON retry also flips the host's
  eager_input_streaming tool flag, so that retry is not byte-identical in tools[].
- B: the Chat Completions normalizer silently drops a raw tool call without a
  function name, so mixed "valid title JSON + nameless tool entry" is accepted.
Both require provider-side malformed output. Optional hardening, not yet done:
force non-streaming on the title fork (removes the inner stream retry class; must
first be re-measured for real cache reads) and reject raw Chat tool_calls before
normalization.
This does NOT impose one total wire attempt on transport failures: exceptions
from the host call pass through unchanged, so legitimate same-route transport
retries (including streaming 5xx -> nonstreaming recovery) can resend the retained
prefix. Synthetic controls observe transient 503 -> JSON in two attempts,
repeated 503 in three attempts before timeout, and 401 in one. No retry may
invoke compaction or an alternate provider. Neither the live parent nor host
modules are patched globally.

## No compaction or summary dispatch

The detached fork disables normal threshold and idle compression, post-turn
micro-compaction and Responses server-side compaction. max_compression_attempts
is zero. Both the fork's _compress_context facade and its engine's compress
entry point reject calls, including force/bypass-cooldown overflow/recovery
entrances. The budget-summary entry rejects too. These are instance-local
changes, never host/core or parent changes. Only the built-in ContextCompressor
is supported; plugin context engines have no proven no-provider-work contract.

The retained history must fit as-is. A provider context-overflow/413/tier error
fails closed, without an auxiliary.compression call, digest, history rewrite or
one-shot fallback. The original system/tools/history prefix is preserved under
the host protocol's normal serialization, with one appended title instruction.
Existing host serialization (for example Chat stripping edge whitespace) is
not a plugin-owned byte-level transcript codec. The native short-prefix parity
test still compares actual parent/fork wire payloads.

## Async deadline, stale fencing and teardown

A dedicated daemon worker runs each synchronous fork off the gateway event
loop. The plugin deadline is 20 seconds, including construction. Cancellation
on deadline, newer evidence revision, /stop/reset/config invalidation, or unload
requests request_hard_interrupt from a separate daemon cancellation thread (an
abort hook itself may wedge). The loop performs a bounded 0.25-second join wait
and drops the result. Per-target tail tasks prevent a blocked fork from parking
the shared consumer or unrelated target; direct writes retain their own
per-target locks. Batches coalesce, with one active tail and a latest follow-up
per target, and one fork slot per native session.

Python cannot forcibly kill a non-cooperative thread. If the worker does not
settle within the join bound, its session slot stays occupied until actual
teardown; a newer request fails closed instead of overlapping it. Cancellation
during construction fences run_conversation even if construction returns late.
Revision validity is also carried in the copied Context and checked at startup,
while awaiting, and before accepting the result. Existing native/Discord title
snapshot and manual-change checks remain in place. Unload closes the consumer's
write authority synchronously before awaiting cleanup.

Every constructed fork attempts, independently and without raising:
_record_review_usage_to_parent(parent, _snapshot_review_usage(fork)), then
shutdown_memory_provider(), then close(). The host recorder currently labels
this ledger usage task='background_review'; that is the actual host accounting
contract, not a plugin-specific title ledger. Only the parent's model-usage rows
may change, not fork transcript/session rows. Before shutdown/close the plugin
severs the shared session_id (AFTER usage/cache accounting), because close()
also cleans session-scoped browser/VM state. The parent transcript, session row
and resource identity must not be closed by this detached fork. Attribution is
best-effort if an uncooperative worker outlives the parent's DB teardown.

## Load gate and residual upgrade risks

At runtime construction (plugin load), cache_fork.host_seams imports and checks
the exact required callables and named argument support, including rejection of
new required arguments: builder, trimmer, hard interrupt, whitelist set/clear,
usage snapshot/record, AIAgent runtime/run/teardown/request-client methods,
compression facade, budget-summary forwarder/target and tool validator. The output gate adds
the streaming/nonstreaming call forwarders and targets, response normalizer,
response-usage accountant, inner retry-loop entrance and terminal interrupt
handler. Signature drift disables auto_title rather than silently dropping the
output gate.
The system-prompt cache split additionally checks the full/static instance-default
names in agent_init._SESSION_STATE and actual code references (attribute names
and literal getattr names, excluding docstrings) in reconstruct_static_prefix,
the cache-policy initializer, initial request assembly and retry redecoration.
These include `_static_rebuild_failed_for` and every cache-policy name listed
above. A host rename disables auto_title at load, even with unchanged function
signatures. This is an internal-name compatibility gate, not a semantic proof.
If unavailable, native generation and ambiguity checking are disconnected with
native_fork_host_abi_unavailable; clear Jev/direct/command status and auto_close
are unaffected. Signatures are necessary, NOT proof of unchanged semantics.
After every host upgrade, re-pin and rerun the real-host transport, tool-denial,
isolation and cancellation regressions before enabling this path.

The transport gate supports exact synchronous OpenAI SDK clients on Chat and
Responses, and exact synchronous Anthropic SDK clients on Messages (API-key or
static bearer, including the SDK's dual-auth/omission behavior). Callable token
providers, HTTP signing/custom auth, and HTTP request hooks fail closed: their
post-comparison authentication cannot be proven here. Unknown SDK/subclass,
Bedrock/Vertex/Gemini-native/ACP/MoA/app-server clients likewise have no proven
seam. This includes official Codex routes installing an HTTP request-compression
hook; the plugin does not assume that hook is auth-neutral. No broader dynamic
OAuth, cloud signing or credential-pool rotation guarantee is made. A changed
parent client or different refreshed request-local auth is rejected, not adopted.

Residual deliberately NOT bypassed: host construction re-reads custom TLS
policy by bound URL; the affinity-header NAME is also looked up by bound URL.
These options are not frozen. A TLS or affinity-name change can still affect the
request, but changed effective SDK authentication headers must fail closed.
Arbitrary third-party middleware/host mutation after the checked client seam is
not certified. No plugin-owned credential/client plumbing is added.
