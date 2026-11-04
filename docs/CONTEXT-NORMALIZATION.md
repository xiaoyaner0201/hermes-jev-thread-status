# Pre-context status-prefix normalization

## Contract and boundaries

operations.normalize_context is a strict bool, omitted=false, independently of
normalize_metadata. Both shipped defaults remain false. normalize.py and its
late llm_request middleware are unchanged.

register() registers pre_gateway_dispatch when operations.enabled is true.
ContextNormalization.pre_gateway_dispatch is async, always returns None, and
changes only event.source, using dataclasses.replace(source, chat_name=...). The
original source remains untouched. Non-field attributes are copied too: a plain
replace would lose _transport_adapter_ref, _authorization_profile_home, _identity
and other plugins' trusted-sender annotations. Dataclass routing/auth fields,
auto_thread_created/auto_thread_initial_name, text and all other event fields
are preserved.

Scope is Discord + chat_type=thread + chat_id=thread_id, not excluded, and either
an in-memory static/dynamic scope matching guild/parent or an enroll_parents
parent. The latter permits consistent normalization on the first message before
enrollment finishes; it does NOT authorize admission, enrollment, title writes
or archival. The parent-opt-in path matches dynamic shape policy: public/private
threads (11/12), cached text/news parent (0/5). A known forum in an explicit scope
can use the adapter's forum path; missing/unknown parents are never guessed.
DMs, channels, other platforms, unscoped/excluded targets stay untouched.

The plugin consults native.get_channel only, requires a real cached discord.Thread
and known TextChannel/ForumChannel parent, and checks source/cache IDs. It requires
chat_name == metadata_path(channel) + channel.name before changing anything. It
never splits a name on '/', searches for arbitrary bracket tokens, or removes
prefixes from guild/parent names. titles.strip_prefixes removes repeated leading
literal configured displays + the immutable in-memory owned_prefixes cache.
Business [EP01], #123, embedded prefixes and unowned lookalikes survive. Empty or
whitespace-only results are rejected. No business-name trim/truncation is added.

Cache misses, stale names/paths and Hermes SemanticThreadRenames display aliases
that differ from the SDK name fail open, even if some visible text looks familiar.
This implementation does not call display_name again: that method itself changes
rename-recovery records. No SDK cache or adapter object is mutated.

Fixed diagnostic keys context_normalized, context_suffix_unknown,
context_empty_name and context_normalize_error saturate at 2147483647. No names,
message text, exception strings or per-thread keys are recorded. All work precedes
the single event.source assignment; an exception leaves the event unchanged.
Flag off/closed/disabled does not even consult the SDK cache.

## Ordering and event loop

Pinned gateway/run_inbound.py:73-108 awaits the hook and interprets action dicts
only as skip/rewrite-text/allow. _hm_admit_event:226-261 bypasses internal events,
awaits this seam at 232, re-reads event.source at 235, then runs authorization.
Busy and command dispatch follow admission. Normalization is not a policy result.

hermes_cli/lifecycle.py:32-38 delegates to PluginManager. In
hermes_cli/plugins_dispatch.py:485-521 async callbacks are awaited on the CALLER's
loop; synchronous callbacks run inline, not in a worker. All callbacks execute
before the gateway scans their collected action results. This hook has no await
points, I/O, SQLite access, fetch calls, sleeps or background tasks. Scope reads
are the bounded in-memory snapshot; it does not call _save_report or enrollment.

No trusted-sender implementation exists in the tracked pinned host source. Tests
therefore register a labelled policy callback through the real manager alongside
the real register()-registered callback, in both orders. They exercise actual
_hm_admit_event, including its source re-read, and preserve role grants, dynamic
trust evidence and allow/rewrite/skip decisions. This is not a claim to have read
or tested an installed third-party trusted-sender plugin. Identity-based policies
are unaffected; a policy intentionally inspecting chat_name will see either the
raw or normalized label depending on registration order.

## Host consumer audit and impact

The source audit scans tracked Python only (not configuration/state/credentials),
excluding tests and website translations. Of the 121 textual references, most platform-adapter references are unrelated
producers. The Discord-reachable consumers and transfers are:

1. Context/pin/agent cache: gateway/session.py:115-122,376-463 uses description in
   Source and chat_name in the scheduled-task origin label. Both lose only the
   status prefix. run_agent_cache.py:706-803 keys and renders from the same source;
   status-only changes now hit the same pin and reuse its exact string object.
   run_turn_runner.py:1145-1151 uses the resulting ephemeral prompt in the agent
   signature. Actual business-name, topic, user, capability or other key-input
   changes still invalidate normally. No provider cache key is overwritten.

2. Routing/session persistence: session.py:131-178 serializes source/context;
   SessionEntry.to_dict at 579 serializes origin. _route_create:1044-1063 uses
   source as origin and chat_name as display_name. session_recovery.py:24-28,
   140-164,326-348 uses incoming source for recovered entries and peer origin_json,
   with display_name fallback. New/recovered snapshots can therefore have a clean
   label. Existing entry display_name/origin and stored transcripts are NOT
   bulk-migrated; old labels may remain or be refreshed according to the host's
   normal create/recovery/peer-update path. SessionDB semantic/user titles are
   separate and are not rewritten by this hook. IDs, session keys and profile
   routing remain unchanged.

3. Agent construction/degraded persistence: run_turn_runner.py:1128 and
   run_turn.py:2479-2481 pass chat_name into normal/background AIAgent constructors;
   agent/agent_init_params.py:19-21 stores _chat_name. run_agent.py:69,335-343 uses
   it in fallback origin_json/display_name when lazily creating the session row.
   These labels are normalized when sourced from a normalized event; no model
   history or user content is edited. Existing cached agents are not mass-mutated.

4. Cron and command origins: run.py:3290-3300 captures chat_name for command jobs;
   _set_session_env:4204-4227 and session_context.py:36-42,117-136 bind the clean
   HERMES_SESSION_CHAT_NAME ContextVar. tools/cronjob_job_args.py:99-107 captures it
   into a NEW job's origin; hermes_cli/blueprint_cmd.py:37 also copies it.
   cron/scheduler_delivery.py:280-376,1597-1630 copies stored origin labels into
   continuation session seeds. Labels change, delivery platform/chat/thread/scope
   IDs do not. Existing stored cron jobs are not rewritten. cron/scheduler.py:2340
   explicitly constructs an empty chat_name and is unaffected.

5. User-facing directories/listings: gateway/channel_directory.py:109,365 uses
   origin.chat_name or persisted display_name as fallback labels. SDK-derived
   live directory names remain raw. mcp_serve.py:144,487-515,648 exposes persisted
   names in listings, search and session/channel metadata, so normalized persisted
   names lose status-prefix search terms. Targets/IDs do not change. /sessions
   views consuming those stored display names inherit the same distinction.

6. /sethome and branching: gateway/slash_commands.py:618-658 uses chat_name as
   HomeChannel.name and in the confirmation. If the USER runs /sethome in a
   normalized thread, the host persists the clean home label normally; the hook
   itself writes no config. Existing homes are not changed. New home labels can
   also appear in later Home Channels prompt lines and startup notifications
   (run_startup.py:1761). slash_commands_branch_thread.py:60 gives a new branch its
   explicit title, falling back to the already-clean source label if absent;
   slash_commands_session.py:1054 serializes that origin. Matrix-only resume/status
   name uses (slash_commands_session.py:870,935,959; slash_commands_status.py:309)
   cannot receive this Discord-only transformation.

7. Auto-thread rename recovery: run_topics.py:275-320,378-408 uses thread identity
   and auto_thread_created/auto_thread_initial_name, NOT chat_name, for eligibility,
   persisted-opening-source recovery and the only_if_current_name rename guard.
   Those fields are preserved. adapter_thread_titles.py:32-104 continues to own
   SemanticThreadRenames and the initial source formatting; neither records nor
   real Discord names are changed. An SDK/display alias mismatch is explicitly
   tested as unchanged + context_suffix_unknown.

8. Live source/voice/relay/hook transfers: run.py:4044-4055 caches a source copy;
   run_inbound_consumer.py:43-46 passes its to_dict() to later plugins. They see
   the clean label. run_voice.py:188 serializes the /voice source; 283-287 rebuilds
   current SDK labels and 349-355 sends a normal MessageEvent, so subsequent
   ordinary ingress can normalize again. gateway/relay/ws_transport.py:189 is an
   ingress producer, not a downstream rewrite; without the local native cache
   verification relay sources stay unchanged. Internal events bypass this hook
   and rely on the host's existing pin reuse/recovery behavior.

9. Logs: pinned inbound/response/auth/skip logs use platform, chat/user/session
   identifiers and message text, not chat_name; these are unchanged. Any later
   logging/serialization of source/context or persisted display_name inherits
   the clean label. Discord SDK raw-channel-name logs remain raw. This hook emits
   no names or new log lines, only the bounded diagnostic counters.
