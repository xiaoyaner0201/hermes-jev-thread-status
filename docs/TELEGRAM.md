# Telegram forum-topic target (interface-first, not live-tested)

## Scope and defaults

The same Consumer/ContextHooks/NativeTitles pipeline now supports Telegram forum
supergroup topics: admitted human direct status, literal command_list routing,
Jev judgement, the exact live-parent cache-parity rename/status fork, unified tail
deduplication, latest-wins pending projections, backoff/circuit recovery, and a
confirmed running /stop effect selecting [已暂停]. An idle pre_command /stop only
invalidates old work; it cannot select that effect status. All existing trigger,
argument and alias-provenance rules are shared with Discord.

This is opt-in and default off. Illustrative plugin settings, NOT applied here:

    operations:
      enabled: false
      title_updates: false
      jev_enabled: false
      telegram:
        enabled: false
        enroll_chats: []
        exclude_topics: []

For an intentional future deployment, both enabled flags and title_updates must
be true to write names. enroll_chats takes negative literal decimal strings,
e.g. ["-1001234567890"], never YAML integers, bools, whitespace repairs, Unicode
digits or zero-prefixed IDs. No chat is implicitly allowed. exclude_topics takes
qualified keys, e.g. ["telegram:-1001234567890:23"], not bare topic IDs. Limits are
64 chats / 512 exclusions; duplicates and unknown fields fail validation.
The SDK comes from the host; this plugin does not install or lazily fetch PTB.

Only an observed PTB message in a chat with type=supergroup, is_forum=True and a
non-General message_thread_id can attest a target. A matching, authorized native
post_gateway_admission then enrolls it; cached human slash commands can bootstrap
command enrollment too. Anonymous sender_chat messages, bot-authored human work,
DM topics, channels, ordinary groups, missing thread IDs, and General (thread 1)
are not enrolled. A service message alone records a name, never admits work.

The pinned adapter maps forum General without an explicit thread ID to "1"
(plugins/platforms/telegram/adapter.py:5871-5886); excluding both absent and 1 is
intentional. It routes ordinary forum messages as chat_type="group", while some
other adapter surfaces use "forum" (adapter.py:798-805, 7071-7094). Both are
accepted only with independent PTB forum identity.

Scope keys are telegram:<chat_id>:<thread_id>. Bare Discord IDs, Discord state
paths, rendering, GET verification, and the Discord budget are unchanged.
Telegram has its own runtime/consumer and prospective state/report directory at
plugin_data/discord-thread-status/telegram; its scope keys remain qualified even
there. The runtime is available as runtime.telegram (report() is separate).
All dynamic targets are keep_open=True, with the existing 1024-target bounded
LRU and in-flight/budget/cooldown eviction fences. Names and human identity
observations are bounded to 1024 each, and early admissions to 128. These caches
are memory-only. Dynamic target eviction forgets its name, attempts, uncertainty,
service-version watermark and cached identities/admissions together; re-enrollment
requires fresh observation. Unload clears all peer caches after in-flight jobs
have been cancelled/joined. No conversation transcript is saved.
Telegram archival and Publisher delivery receipts are deliberately unavailable;
no close/delete/reopen topic call is made.

## Observation cannot consume core handlers

register_platform_handler('telegram', factory) receives the PTB Application, not
a Bot. The factory installs TypeHandler(Update, callback, block=False) into its
own group (-918), not group 0 or 99. It never raises ApplicationHandlerStop,
returns an action=handled reply, changes the adapter, or performs a remote call
inside the observation callback. SDK observation alone invalidates old decisions;
only native admission/control authority enters new work. Because block=False can
run after admission, exact (qualified target, message ID) joins are bounded and
can complete in either order; a bot observation cannot complete that join.

PTB 22.8 processes at most one matching handler per group, but continues to
other groups (_application.py:1298-1321, 1335-1339). The pinned Hermes late-plugin
hoister moves handlers only within the group in which a factory added them
(adapter.py:2904-2923). A separate group is therefore essential: returning None
from a group-0 observer would NOT preserve core's catch-all. Tests exercise both
the real PTB dispatcher and the real adapter hoister/PluginContext registry.
Core groups 0 and 99 retain their original handler identities and order.

Normal bot messages are ignored. Telegram-generated forum_topic_created and
forum_topic_edited service objects are observed even when the actor is a bot.
Edited-name attribution compares the actor's exact user ID with Application.bot.id,
not actor.is_bot. PTB 22.8 exposes that ID from its cached get_me User:
telegram/_bot.py:539-562; Application stores the Bot at
telegram/ext/_application.py:306. Bot.initialize caches get_me at
telegram/_bot.py:861-866 (get_me stores the User at 1013). The observer never calls
get_me or any other remote endpoint. An unavailable cached bot identity parks
bot-authored edited names rather than guessing attribution.
Icon-only service edits have name=None and do not erase the known name. Older
service message (date, message_id) versions cannot roll back newer observations;
this version ordering alone does not order service echoes against local writes.

## Weaker verification than Discord: there is no getForumTopic

TelegramPeer mirrors get_thread/rename/get_message/archive/page, but the meanings
are explicit:

- rename calls Bot.edit_forum_topic(chat_id=int(chat),
  message_thread_id=int(topic), name=desired). A True result acknowledges success;
  BadRequest("Topic_not_modified") (case/underscore variants) acknowledges equality.
  Before dispatch it records the desired name and a monotonic write sequence.
  A memory-only window retains eight attempts per target, at most 1024 targets,
  including in-flight and acknowledged attempts; this is not a remote operation ID.
- get_thread returns ONLY the last observed service-message name or the name of
  our own acknowledged edit. It is NOT an independent network readback.
  A uniquely matching own-actor echo does not replace that baseline, revoke
  business ownership, or clear an approved proposal, before or after acknowledgement.
  In particular, an older acknowledged attempt's echo cannot roll the baseline
  back past a newer acknowledged write. Own prefix writes preserve any existing
  external ownership restriction.
- get_message returns only the exact locally observed PTB human identity/body.
  Bot API has no arbitrary getMessage equivalent either. Native admission must
  match the observed user ID; there is no fabricated message fetch.
- archive/page fail closed. manage_threads on this view means an attempt is
  allowed by local enrollment, not a fetched can_manage_topics permission.
  Telegram's response remains the permission authority.

No topic name is inferred from chat.title, chat_topic bindings, model text or
session labels. Existing topics have no usable name after process startup until
a created/edited service observation arrives. Until then status is held as latest
pending state with no write/poll. An operator's later topic rename can seed the
name. A service/cache miss is not filled with a guessed business title. After a
name-cache eviction a pending job parks rather than spinning.

An own-actor edited name absent from the attempt window (including native Hermes
writes using the same Bot), repeated-name matches with ambiguous ordering, or an
echo whose ordering conflicts with a concurrent external observation is NOT an
authoritative business baseline. These cases park via awaiting_name, with no
rename/poll, until a later authoritative service-name observation. A failed or
unconfirmed attempt's echo cannot confirm a business baseline either. Retained
old echoes and stale acknowledgements cannot clear this uncertainty. Evicting an
uncertainty marker also discards its unusable cached name, never revives it.
Own-actor echoes for fully forgotten, unenrolled targets are ignored before
recording a service watermark or uncertainty. Fresh created/external observations
can still bootstrap; unknown own writes for live known targets still park.
TelegramRuntime.rename_report (also report().renames) adds awaiting_name and
uncertain_reason to each pending target. Reasons include name_unobserved,
own_echo_unknown, own_echo_ambiguous, own_echo_order_uncertain,
own_echo_unacknowledged and bot_identity_unavailable. A parked pending target has
scheduled=False once existing scheduled work exits; no timer is created to poll.

No independent GET, CAS, permission readback, history scan or delivery proof is
claimed. Lost service updates, updates delivered late relative to an external
writer, reconnect gaps, an API timeout that actually applied, or another writer
between observation and edit remain uncertain. An external edit observed while
our edit is in flight is not covered by our stale success acknowledgement.
This cannot prevent an already-dispatched write from racing a remote writer.
Topic length is capped at the Bot API's 128 characters; prefix addition that
would not fit is skipped, not allowed to truncate someone else's business name.
Generated business names still use the engine's conservative common validator.

TELEGRAM_RENAME_LIMIT=1 and TELEGRAM_RENAME_WINDOW_SECONDS=1 provide local
per-target pacing, not a statement of Telegram server quotas. Discord retains
2 possibly-dispatched names per 600 seconds. Telegram uses the same latest-wins
scheduler, bounded exponential failure backoff (120-second initial floor), and
circuit/probe machinery. RetryAfter.retry_after is honored as either int or
timedelta, including values above the local cooldown. Forbidden, TimedOut and
other BadRequest failures do not update the last-known confirmed name. Repeated
failures open the existing circuit; a successful/equal probe closes it. There is
no automatic permission escalation or blind immediate retry.

## External/native business-name lineage

Every accepted external edited-name observation is business lineage, even if
its text equals the cached name or a recorded attempt. This includes humans,
other bots/different-ID native writers, missing actors and sender_chat actors.
Each advances the name identity/revision and fences in-flight acknowledgements;
deduplication uses service versions, not text equality. Created-name bootstrap
keeps its separate rules. Own-actor names use the
attribution/uncertainty rules above; actor.is_bot alone grants no ownership.
For external lineage, approved pending business proposals are dropped; only the
current status prefix is reapplied to the newly observed business name.
The assessment captures a peer lineage token before awaiting work and revalidates
it after decision, generation, auxiliary and name-read boundaries, before native
commit, and after the final read before business dispatch. Revocation drops only
the business proposal: a selected status prefix can still apply. Own acknowledged
writes preserve the token; external observations, uncertainty and forget/rebootstrap
cannot restore an older token. Tokens live in bounded name/proposal rows, not a
tombstone map. Discord's peer hooks are permissive and retain its existing fences.
Business projection cannot bootstrap/reacquire
ownership on that external lineage, even if SessionDB happens to have the same
string. Initial created-name lineage can use the existing matching native
snapshot ownership gate, so an authorized rename still uses Jev + the real
bound main-model cache-parity fork; prefix writes alone grant no business right.

The pinned native one-time auto-title writer is actually a DM-topic lane:
gateway/run_topics.py:87-92 requires _is_telegram_dm + topic mode and excludes
General. gateway/run_turn_runner.py:879-886 attaches its title callback;
run_topics.py:477-545 checks the disable switch, skips operator-declared DM
topics, verifies the session binding, and eventually calls rename_dm_topic or
edit_forum_topic. Forum topics in this implementation do not overlap that pinned
native lane. Nevertheless, externally observed names (including a future native
forum writer) are preserved, not contested. DM topic support remains off.
The adapter's rename_dm_topic uses edit_forum_topic at adapter.py:2571-2579;
this is not a read endpoint and does not give us a stronger baseline.

## Prompt/context evidence: no Telegram name normalization

For the pinned forum path, the live topic name does NOT enter native title
metadata in the main prompt:

- adapter.py:7090-7094 sets chat_name from chat.title (the GROUP title), thread_id
  from the routing normalizer, and chat_topic from _resolve_topic_binding.
- adapter.py:7015-7038 resolves forum chat_topic ONLY from config.extra.group_topics
  name bindings; it does not read created/edited service names in the group path.
  The DM-specific created-name handling at 7003-7014 does not apply to our scope.
- gateway/session.py:120-122 builds Source from the group label plus thread ID;
  build_session_context_prompt at 397-406 inserts Source and the config-bound
  Channel Topic. The origin label at 454-455 uses chat_name, still the group title.

Therefore no Telegram metadata middleware is registered and no prompt/history
normalization is added. A test builds an actual adapter MessageEvent and the real
main context prompt with a synthetic service topic name, verifies its absence,
and separately verifies a config binding still appears as chat_topic. This is
not a claim that user text or quoted topic names can never occur in conversation.

Context binding still matters for judgement/forks: gateway/session_context.py:
115-144 and gateway/run.py:4213-4225 bind platform/chat/type/thread/user/key as
ContextVars. Telegram normally has an empty SCOPE_ID, NOT a Discord guild. The
plugin validates the raw route then constructs a qualified internal target and
chat-scoped identity; it does not rewrite the gateway ContextVars or session key.
The exact actual agent/session/turn/task/profile/key and weak-reference checks
remain in force, including empty raw ID on reused turns. Tool/stage/final hooks
feed the same tail, not a second Telegram assessment loop. The pinned admission
payload is source.to_dict() + platform/session_key/message_id/text
(gateway/run_inbound_consumer.py:43-47). The confirmed stop hook carries the real
source platform (gateway/run_agent_cache.py:552-558); pending sentinel/noop stops
still do not emit that effect. pre_command uses the same core callback semantics.

## Still needs an explicitly authorized real-bot trial

There is NO Telegram bot configured on this machine. Nothing was installed,
enabled, restarted, connected to Telegram/Discord/Jev/a provider, or deployed.
No real rename, flood-control, permission or cache-hit claim is made. Before
production, a separate trial must settle service-message delivery/echo ordering
for the editing bot (including native/manual edits), reconnect/update gaps,
actual can_manage_topics/topic-creator permissions and Forbidden behavior,
server retry_after scope/limits, and Unicode name limits/client rendering. Actual
model/Jev accuracy, transport/cache usage and multi-writer race behavior also
remain live acceptance questions. No additional enrollment authority should be
inferred from these synthetic tests.
