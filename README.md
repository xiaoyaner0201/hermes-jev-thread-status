# hermes-jev-thread-status

**English** · [简体中文](README.zh-CN.md)

![A robot stamps Discord thread tickets RUNNING, NEEDS FEEDBACK and DONE; finished tickets slide into an ARCHIVE box](docs/images/banner.en.jpg)

Jev-powered Discord thread status titles for [Hermes Agent](https://github.com/NousResearch/hermes-agent): `[Running]` → `[Needs feedback]` → `[Done]`, auto-retitle, delayed archive.

The plugin watches the task threads Hermes works in and keeps a short status prefix at the front of each thread title, so a channel's thread list reads like a board. The status is classified by [TypeSafe Jev](https://typesafe.ai) from what actually happened in the turn: the user's request, tool results and the visible reply. Optionally, the main model also refreshes the business part of the title when the topic really changes, and a finished thread can be archived after a per-status delay. Telegram forum topics are supported too.

```text
#open-source
├─ [Running] Fix reconnect rebinding in gateway
├─ [Needs feedback] Docs: plugin catalog submission
├─ [Waiting on external] PR review for streaming retries
└─ [Done] Release notes v0.4
```

<!-- A real Discord screenshot will replace the text sketch above. -->

## What it does

- **Status prefixes from your own vocabulary.** You define the statuses (display text plus a one-line description) in a YAML file. Each status says which events can select it: a new user message (`direct`, set immediately), a tool result or an assistant reply (`jev`, classified), or a literal command such as `/stop`.
- **Classification by Jev, not by the main model.** One small Jev request per batch picks a status from the allowed set, or `NO_CHANGE`. A status change needs confidence ≥ 0.9; anything unclear keeps the previous status.
- **Business titles that follow the topic (opt-in).** Jev only decides *whether* the title is stale. If it is, the main model writes the new name in a short fork of the live session that reuses the cached prompt prefix. Human renames are respected and never overwritten.
- **Conservative archiving (opt-in).** A status can carry `auto_close: true` with a delay. Archiving requires two independent Jev judgements, a verified final message, no pending work, and nothing new in the thread before the timer fires. New activity cancels the candidate or reopens the thread.
- **Per-channel rule sets.** Different parent channels can use different vocabularies, for example a PR-tracking channel with `[Waiting on external]` and a news channel with `[To read]`.
- **Rate-limit aware.** Discord allows only a couple of thread renames per ten minutes. The plugin budgets renames per thread, coalesces to the latest state and retries later instead of spamming requests.
- **Telegram forum topics** use the same engine (renaming only, no archiving).

Everything is off by default. Installing the plugin changes nothing until you enable it and list which channels it may manage.

## Requirements

- Hermes Agent, v0.22.2 line. Developed and tested against commit `bf4cf32`. Read [Known limitations](#known-limitations) before running it on a newer release.
- Python ≥ 3.11, `httpx>=0.28,<0.29`, `PyYAML>=6,<7`. Discord support uses the `discord.py` that Hermes already ships.
- A TypeSafe API key in `TYPESAFE_API_KEY` for Jev classification.
- The Discord bot needs *Manage Threads* in the channels it manages, to rename and archive threads.
- POSIX (tested on macOS).

## Install

```bash
hermes plugins install xiaoyaner0201/hermes-jev-thread-status
```

You can also clone it into your plugins directory as a directory plugin (entry point: root `plugin.yaml` + `register(ctx)`). The wheel exposes a `hermes_agent.plugins` entry point as well.

Store the Jev key with the profile's other secrets:

```bash
hermes config set TYPESAFE_API_KEY <your-key>
```

## Configure

1. Copy [`examples/discord.yaml`](examples/discord.yaml) and edit the statuses. [`examples/channel-rules.yaml`](examples/channel-rules.yaml) shows per-channel rule sets.
2. Enable the plugin and point it at the vocabulary file:

```yaml
plugins:
  enabled: [discord-thread-status]
  entries:
    discord-thread-status:
      settings:
        vocabulary_file: /absolute/path/to/discord.yaml
        operations:
          enabled: true
          title_updates: true          # allow renaming threads
          jev_enabled: true            # send minimal, redacted turn evidence to Jev
          enroll_parents: ["<parent channel id>"]   # threads under these channels are managed
          exclude_threads: []
          archive_enabled: false       # keep archiving off until you trust the statuses
          normalize_context: false     # optional: strip status prefixes before the session context is built
          telegram:
            enabled: false
```

3. Restart the gateway and start a new session. The vocabulary is injected once into the frozen system prompt, so existing sessions keep their old prompt.

Check your files offline (no network, no secrets read):

```bash
hermes thread-status validate --config /absolute/path/to/discord.yaml
hermes thread-status doctor --config /absolute/path/to/discord.yaml --operations /absolute/path/to/operations.yaml
```

A minimal vocabulary:

```yaml
auto_title: true
triggers: {user_message: true, tool_message: true, assistant_message: true}
prefixes:
  - display: "[Running]"
    description: "Working on the request in this thread."
    triggers: {user_message: direct, tool_message: jev, assistant_message: jev}
  - display: "[Needs feedback]"
    description: "The next step needs the user to answer, review or act."
    triggers: {assistant_message: jev}
  - display: "[Done]"
    description: "The agreed work is finished and the result has been reported."
    triggers: {assistant_message: jev}
    auto_close: true
    auto_close_delay_seconds: 180
```

## What leaves your machine

- **Jev (api.typesafe.ai).** When `jev_enabled` is true, each classification sends a bounded excerpt of the current turn (the user's request, the related tool batch, the visible reply, the previous status) with your `TYPESAFE_API_KEY`. Bearer tokens, `key=value` secrets and e-mail addresses are redacted on a best-effort basis; this is not a secret scanner. No retries, 12 s deadline, 64 KiB response cap, proxy environment and redirects ignored.
- **Your main model provider.** Title generation runs as a fork of the live session on the provider route that session already uses. It replays the session's prefix (that is what makes it cache-friendly) plus one short instruction. Nothing is written to the session transcript.
- **Discord / Telegram.** Thread name reads and edits, and archive/unarchive if enabled.
- **Local state.** A small SQLite database and `status.json` under `<HERMES_HOME>/plugin_data/discord-thread-status/`.

## Known limitations

The plugin reaches into Hermes internals in three places. Each one is pinned and fails closed, but none is a public plugin API, so a Hermes upgrade can switch the affected feature off until the plugin is updated:

1. **Reload / reconnect recovery** reads the gateway's internal runner and adapter objects so the plugin can rebind after a hot plugin reload. It checks SHA-256 fingerprints of four host source files and does nothing if they differ (they differ on v0.22.7). Cold-start wiring is unaffected.
2. **Title generation** uses the host's internal cache-parity fork (`agent.background_review.build_cache_parity_fork` and related helpers) so the main model can name the thread on the cached prefix. Signatures and internal names are checked at load; on a mismatch `auto_title` turns off and status prefixes keep working.
3. **Jev key lookup** reads `TYPESAFE_API_KEY` through `agent.secret_scope` helpers, binding the plugin's own profile under multi-profile setups. That path also uses an internal launch-profile helper.

Other limits:

- Hermes does not yet report a final-delivery receipt for its own replies, so automatic archiving of those threads stays off. Archiving works for messages reported through the trusted publisher API.
- Follow-up messages sent while a session is busy are not classified; they only cancel stale decisions.
- Classification quality depends on your status descriptions. Real Jev accuracy, Discord rate limits under load and cache hit rates are not measured by the test suite.
- Telegram support has been exercised only against a synthetic peer.

Details: [docs/REQUIRED-HOST-SEAMS.md](docs/REQUIRED-HOST-SEAMS.md) (the public hooks that would remove these couplings), [docs/CACHE-PARITY-FORK.md](docs/CACHE-PARITY-FORK.md), [docs/RELOAD-RECOVERY.md](docs/RELOAD-RECOVERY.md), [docs/COVERAGE.md](docs/COVERAGE.md).

## Development

```bash
"$HERMES_PYTHON" scripts/test.py --host "$HERMES_SOURCE"   # full suite against a Hermes checkout at bf4cf32
"$HERMES_PYTHON" scripts/test.py                            # library tests only; host tests are skipped
"$HERMES_PYTHON" scripts/package.py                         # build and verify the wheel in .artifacts/
```

The test runner builds a clean environment (task-local `HOME`, `HERMES_HOME` and `TMPDIR`), allows loopback networking only and never uses real keys. Host tests start a real `python -m gateway.run` with the real `discord.py` SDK against a synthetic local Discord and model provider.

More docs (mostly in Chinese): [behaviour details](docs/BEHAVIOR.zh-CN.md), [triggers](docs/TRIGGERS.md), [closure](docs/CLOSURE.md), [channel rules](docs/CHANNEL-RULES.md), [dynamic enrollment](docs/DYNAMIC-ENROLLMENT.md), [session titles](docs/SESSION-TITLES.md), [context normalization](docs/CONTEXT-NORMALIZATION.md), [Telegram](docs/TELEGRAM.md), [provenance](docs/PROVENANCE.md).

## License

MIT. See [LICENSE](LICENSE).
