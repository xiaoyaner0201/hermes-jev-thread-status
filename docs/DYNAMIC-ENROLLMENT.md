# Dynamic enrollment by parent channel

operations.enroll_parents is an opt-in allowlist of parent-channel IDs. Its shipped
and omitted value is []. operations.exclude_threads defaults to [] and prevents
automatic enrollment of those thread IDs. Static operations.enrollments remains
supported, with its existing task/guild/parent/kind/keep_open semantics.

Only literal, positive, ASCII decimal strings of at most 20 characters are valid
IDs: quote IDs in YAML. Integers, booleans, leading zeroes, Unicode digits, empty
values and duplicate entries are rejected. Limits are 64 parents, 512 exclusions
and 128 static enrollments. A static thread also listed in exclude_threads is a
configuration error rather than an ambiguous precedence rule. Static and dynamic
scopes otherwise coexist; dynamic discovery never replaces a static enrollment.

Synthetic example only (not production configuration):

    operations:
      enabled: false
      title_updates: false
      enrollments: []
      enroll_parents: ["323456789012345678"]
      exclude_threads: ["523456789012345678"]

Configuring parents does not enable the plugin, title updates, Jev, semantic
model calls or archival. Those retain their independent all-off defaults.

## Authority and event paths

No title, prefix, model output, tool-result text, channel name or ID embedded in
text grants enrollment. Arbitrary SDK on_message, message edits, interactions,
non-admitted messages and bot messages cannot enroll an unknown thread. Consumer
events submitted without scope membership remain ignored.

A first trusted event posts work onto the plugin's owning loop. Enrollment requires
both gateway provenance and a fresh peer GET of the thread, with a ten-second GET
deadline. The GET must confirm the exact thread ID, matching source guild, an
allowlisted parent, type 11 or 12 (public/private thread), archived=false,
locked=false and the existing permitted() manage_threads/scope checks. Exclusions
are checked before enrollment. Unknown source or API facts fail closed.

Forum/media posts are deliberately NOT dynamically enrolled. A forum post can
also be type 11, so checking the thread type alone is insufficient. DiscordPeer
records the actual SDK parent channel type; dynamic enrollment accepts text/news
parents (0/5) only and rejects forum/media/unknown parents. Type 10 announcement
threads are also outside this dynamic policy. Existing static eligibility is
unchanged, including permitted()'s existing type 10/11/12 support.

The connected entry points are:

- post_gateway_admission: platform=discord and a thread source with a guild/scope.
  Before enrollment, GET the exact message and verify bot=false and author ID
  against the gateway source. Then enroll and process the normal user event,
  including its immediate direct status rename. Slash text never becomes user work.
- Configured pre_command events and canonical stop effects: the pinned host
  producers omit a source dictionary. For an unknown thread, require the host's
  Discord/thread session-key shape, matching active profile/home, an actual
  SDK-cached Thread and its latest cached human slash-command message. The command
  must match the observed event, and an exact message GET must corroborate its
  non-bot author. The source guild comes from the native gateway cache, NEVER from
  the eligibility GET. Missing/disabled message cache, non-thread keys, a bot or
  unrelated latest message fail closed; a subsequent trusted event can retry.
  Other configured command observations select status but are not successful
  command effects or final-delivery receipts. Canonical stop is the exception:
  pre_command (whatever alias was used) may enroll and invalidate, but NEVER
  selects a status. The idle handler's "No active task to stop." must not publish
  [已暂停]. Only agent_loop_stopped with stop_command/stop_command_handler selects
  the configured /stop status. The live stop path emits that effect without
  pre_command; a pending sentinel emits neither and cannot publish paused.
  Confirmed effects retain canonical_command's conservative argument-qualified
  precedence. pre_command supplies exact literal arguments, INCLUDING empty or
  whitespace-only args: route alias_used/command plus args_raw.strip() through
  config.route('command', literal), preserving literal first-match order.
  Quick aliases are checked using the pinned producer's one-step type=alias
  transformation, including built-in precedence and forwarded arguments. Because
  the hook omits runner/config/source, the synchronous observer checks the exact
  _hm_command_hooks code object and matching key/command/args on its callback
  stack, then snapshots only alias targets via that runner's _hm_quick_commands.
  This reads the producer's effective in-memory config, not config/credential
  files, and retains no runner/frame. Detached hooks have no rewrite authority.
  Provenance errors disable alias authority only; command invalidation is preserved
  and quick_alias_provenance_error counts capture exceptions on the owning loop.
  A rewritten cached command must equal the full observed literal; arbitrary
  cached slash messages, exec/prompt commands and guessed aliases are rejected.
- pre_llm_call and tool/assistant/interim hooks: task_route still validates the
  gateway ContextVars, exact context-bound live agent/session/turn/task/key,
  profile/home, non-delegated context and thread/guild. For an unknown thread,
  verify the original source message's non-bot author before enrollment. Bootstrap
  its admission/turn association without inventing a user-message body, then run
  the normal hook path. If the cold human admission is in flight, join it instead
  of stealing its direct status. A bootstrap captures its ordering token before
  any await and rechecks after message identity and eligibility/enrollment reads.
  Other hooks for that bootstrap may join it. A later real admission/control
  replaces ownership without being cancelled; superseded bootstraps are dropped
  with context_bootstrap_superseded, even after the newer admission has finished.
  Existing source/agent/turn and enrolled-thread generation guards are not relaxed.
  Hook output still does not prove delivery.

Known limitation (not hardened here): the optional per-user session
key suffix is format-checked, not compared with the cached author. The latest
same-thread cached human command is not correlated with an exact current-event
message ID or freshness fence; GET verifies identity but not edited command text.
Unrewritten commands retain verb-only comparison, not full argument equality.
These are same-thread provenance precision limits, not additional enrollment
authority: the native Thread/guild/profile/home and eligibility checks still
apply. An authoritative gateway message/caller seam is needed for stronger
correlation; a broad age/body-match heuristic is not a substitute.

Each dynamic Enrollment is kind='task', task=thread_id (the task_id exposed by
configuration/API terminology), keep_open=True. Consequently auto-close NEVER
applies to dynamic threads, even if a prefix has auto_close=true and a publisher
supplies a final receipt. To authorize closure, explicitly configure a static task
with keep_open=false and satisfy all the existing independent closure gates.

## Bounds, concurrency and restart

The consumer and closure scope registries, generation counters and write locks
are initialized lazily on enrollment, on the same loop as event processing.
Durable outcome/business-projection rows are created only by their existing
status/title paths; enrollment itself does not create a closure candidate or a
business-title ownership fingerprint. Concurrent first events serialize the
eligibility GET/insertion and count one enrollment. Admission tokens fence slow
older first-message and context-only reads against newer human/control events.

There are at most 1024 dynamic scopes, in addition to static scopes. The LRU is
touched by accepted events/activity. Capacity evicts only an idle dynamic scope:
no admission/enrollment pin, locked writer, pending/direct/tail/rename job,
projection, receipt promotion or closure candidate. A scope with unexpired local
PATCH accounting, backoff or circuit cooldown is not evictable either; eviction
must not reset the rename budget. If every scope is busy, discovery is refused
(enroll_capacity_busy), with no PATCH, and may retry on a later trusted event.
Mailbox/admission/enrollment jobs retain their existing bounded loop bridge.

Eviction removes runtime bindings and idle per-thread state, never cancels work
in order to make room. Generation seeds do not repeat for evicted/re-enrolled
threads. The next qualifying trusted event can re-enroll an evicted thread.
The dynamic enrollment registry is memory-only: no scope authority is restored
from disk after restart. Re-enroll on the next trusted event. Existing durable
static closure/recovery journals and business-title ownership rules are unchanged.
Shutdown cancels and joins outstanding enrollment jobs with the other plugin jobs.

## Diagnostics

Runtime report/status.json includes enrolled_threads (static + dynamic) and
dynamic_threads (count only). Offline doctor reports dynamic_threads=0 for an
unstarted config and counts of configured parents/exclusions; --state-dir exposes
the last runtime snapshot. No new list of private thread IDs is added. Existing
pending-rename/candidate/outcome reports retain their existing target detail.

Counters: enroll_dynamic, enroll_rejected_parent, enroll_rejected_excluded,
enroll_rejected_unverified and enroll_evicted. They appear when nonzero, like other
existing diagnostics. Capacity and job-pressure counters are enroll_capacity_busy
and enroll_queue_full. context_bootstrap_superseded counts dropped stale context
discovery. Enrollment rejection never means a successful rename.
