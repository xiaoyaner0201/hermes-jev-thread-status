<div align="center">

# 🏷️ hermes-jev-thread-status

**Your Discord thread list becomes a task board: every thread Hermes works in carries a live status, `[Running]` → `[Needs feedback]` → `[Done]`, judged by TypeSafe Jev from what actually happened.**

English · [简体中文](README.zh-CN.md)

![License](https://img.shields.io/badge/license-MIT-blue) ![Hermes](https://img.shields.io/badge/Hermes-v0.22.2-8A2BE2) ![Jev](https://img.shields.io/badge/classifier-TypeSafe%20Jev-0F9D9A) ![Discord](https://img.shields.io/badge/Discord-threads-5865F2) ![Telegram](https://img.shields.io/badge/Telegram-forum%20topics-26A5E4) ![Tests](https://img.shields.io/badge/tests-1078%20passed-2E8B57) ![Status](https://img.shields.io/badge/status-early-orange)

</div>

<p align="center"><img src="docs/images/banner.en.jpg" width="860" alt="A robot stamps Discord thread tickets RUNNING, NEEDS FEEDBACK and DONE; finished tickets slide into an ARCHIVE box"></p>

---

If you run [Hermes Agent](https://github.com/NousResearch/hermes-agent) in Discord, the work spreads across dozens of threads, and the channel list doesn't tell you which ones are still running, which are waiting on you and which are finished.

This plugin keeps a short status at the front of every thread title, so the list itself answers that. A run in a demo server:

<p align="center"><img src="docs/images/screenshot.en.png" width="860" alt="Discord sidebar with threads titled [Done], [Waiting on external], [Needs feedback], [Running], [Tracking] and [To read]. In the open thread a user asks for a catalog entry draft; the thread is renamed to [Running] when the request arrives and to [Needs feedback] after the reply asks the user to decide."></p>

The request arrives and the thread turns `[Running]` at once. The reply ends by handing a decision back to the user, so Jev moves it to `[Needs feedback]`. Both renames show up in the thread as Discord records them. The words in brackets are yours to define.

## ✨ Highlights

- **🏷️ Your own statuses:** a YAML list of display text plus a one-line description. Each status says which events may select it: a new user message (set at once), a tool result or a reply (judged by Jev), or a literal command such as `/stop`.
- **🧠 Judged by Jev, not the main model:** one small Jev request per batch picks a status from the allowed set, or `NO_CHANGE`. A change needs confidence ≥ 0.9; anything unclear keeps the old status.
- **✏️ Titles that follow the topic (opt-in):**
  - Jev only decides whether the title has gone stale.
  - If it has, the main model writes the new name in a short fork of the live session, reusing its cached prompt prefix.
  - A name you set by hand is never overwritten.
- **🗄️ Careful archiving (opt-in):** a status can archive its thread after a delay. That takes two independent Jev judgements, a verified final message, no pending work and a quiet thread. Any new activity cancels it or reopens the thread.
- **🧭 Rules per channel:** a PR channel can use `[Waiting on external]` while a news channel uses `[To read]` and `[Tracking]`.
- **⏱️ Rate-limit aware:** Discord allows two thread renames per ten minutes. The plugin budgets them per thread, keeps only the latest state and retries later instead of hammering the API.
- **💬 Telegram forum topics** run on the same engine (rename only).
- **🔒 Off by default:** installing changes nothing until you enable it and list the channels it may manage. Trusted kickoff binding is also opt-in and requires an explicit sender ID and plugin ID.

## 🗺️ How it works

```mermaid
flowchart LR
    U["💬 user message"] -->|"direct"| S
    T["🔧 tool results"] --> J
    R["🤖 visible reply"] --> J
    J["🧠 TypeSafe Jev<br/>pick a status or NO_CHANGE"] -->|"confidence ≥ 0.9"| S["status"]
    S --> Q["⏱️ rename budget<br/>2 per 10 min, latest wins"]
    Q --> D["🏷️ Discord thread title"]
    J -. "title stale?" .-> F["✏️ main model, cached fork<br/>writes the new name"]
    F --> Q
    S -. "auto_close status" .-> A["🗄️ delayed archive<br/>double-checked, cancelled by activity"]
```

## 🚀 Quick start

**1. Install and store the Jev key**

```bash
hermes plugins install xiaoyaner0201/hermes-jev-thread-status
hermes config set TYPESAFE_API_KEY <your-key>
```

**2. Write your statuses** (copy [`examples/discord.yaml`](examples/discord.yaml) and edit it)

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

**3. Turn it on for your channels** in `config.yaml`

```yaml
plugins:
  enabled: [discord-thread-status]
  entries:
    discord-thread-status:
      settings:
        vocabulary_file: /absolute/path/to/discord.yaml
        operations:
          enabled: true
          title_updates: true
          jev_enabled: true
          enroll_parents: ["<parent channel id>"]   # threads under these channels are managed
          kickoff_trusted_user_id: "<trusted Discord user id>"  # optional; empty disables kickoff binding
          kickoff_plugin_id: "<trusted kickoff plugin id>"       # optional; pair with the sender ID
          archive_enabled: false                    # turn on once you trust the statuses
```

**4. Restart the gateway and start a new session.** The statuses go into the frozen system prompt once, so existing sessions keep their old prompt.

> [!TIP]
> Check your files offline first. Neither command touches the network or reads secrets.
> ```bash
> hermes thread-status validate --config /absolute/path/to/discord.yaml
> hermes thread-status doctor --config /absolute/path/to/discord.yaml --operations /absolute/path/to/operations.yaml
> ```

The Discord bot needs **Manage Threads** in those channels. [`examples/channel-rules.yaml`](examples/channel-rules.yaml) shows different statuses per channel, and [`examples/operations.yaml`](examples/operations.yaml) lists every switch.

## ⚙️ Requirements

| | |
|---|---|
| Hermes Agent | v0.22.2 line, developed and tested on `bf4cf32` (tag [`hermes-v0.22.2`](https://github.com/xiaoyaner0201/hermes-jev-thread-status/releases/tag/hermes-v0.22.2)) |
| Python | ≥ 3.11 with `httpx>=0.28,<0.29` and `PyYAML>=6,<7`; Discord uses the `discord.py` that ships with Hermes |
| Jev | a TypeSafe API key in `TYPESAFE_API_KEY` |
| OS | POSIX, tested on macOS |

## 🔍 What leaves your machine

| Destination | What is sent |
|---|---|
| **Jev** (api.typesafe.ai) | With `jev_enabled` on: a bounded excerpt of the current turn (request, related tool batch, visible reply, previous status). Bearer tokens, `key=value` secrets and e-mail addresses are redacted on a best-effort basis; this is not a secret scanner. 12 s deadline, no retries, 64 KiB response cap, proxies and redirects ignored. |
| **Your model provider** | Title generation forks the live session on the route it already uses: the cached prefix plus one short instruction. Nothing is written to the transcript. |
| **Discord / Telegram** | Thread name reads and edits; archive and unarchive if enabled. |
| **Local disk** | A small SQLite database and `status.json` under `<HERMES_HOME>/plugin_data/discord-thread-status/`. |

## ⚠️ Known limitations

> [!WARNING]
> Three features reach into Hermes internals. Each is pinned and fails closed, but none is a public plugin API, so a Hermes upgrade can switch that feature off until the plugin catches up. Status prefixes keep working.

1. **Reload and reconnect recovery** reads the gateway's runner and adapter objects so the plugin can rebind after a hot reload. It checks SHA-256 fingerprints of four host files and stands down when they differ (they do on v0.22.7). Cold starts are unaffected.
2. **Title generation** uses the host's cache-parity fork (`agent.background_review.build_cache_parity_fork` and helpers). Signatures are checked at load; on a mismatch `auto_title` turns off.
3. **Jev key lookup** reads `TYPESAFE_API_KEY` through `agent.secret_scope`, so each profile in a multi-profile gateway uses its own key.

Also:

- Hermes does not yet report a delivery receipt for its own replies, so those threads are not archived automatically. Messages reported through the trusted publisher API are.
- Messages sent while a session is busy are not classified; they only cancel stale decisions.
- How well statuses are picked depends on your descriptions. Real Jev accuracy, Discord rate limits under load and cache hit rates are not measured by the tests.
- Telegram has only been exercised against a synthetic peer.

[docs/REQUIRED-HOST-SEAMS.md](docs/REQUIRED-HOST-SEAMS.md) lists the public hooks that would remove these couplings.

## 🧪 Tests

```bash
"$HERMES_PYTHON" scripts/test.py --host "$HERMES_SOURCE"   # full suite against a Hermes checkout at bf4cf32
"$HERMES_PYTHON" scripts/test.py                            # library tests only
"$HERMES_PYTHON" scripts/package.py                         # build and verify the wheel
```

1078 tests pass on `bf4cf32`. The runner uses a task-local `HOME`, `HERMES_HOME` and `TMPDIR`, allows loopback networking only and never reads real keys. Host tests start a real `python -m gateway.run` with the real `discord.py` against a synthetic local Discord and model provider.

## 📁 Layout

```text
thread_status/   the plugin: engine, Jev client, rename scheduler, archiving, Telegram, CLI
examples/        statuses, per-channel rules, operations switches
docs/            design notes (mostly Chinese) and the host hooks this plugin needs
scripts/         test runner, packaging, synthetic Discord for host tests
tests/           70 test modules
```

More reading: [behaviour details](docs/BEHAVIOR.zh-CN.md) · [triggers](docs/TRIGGERS.md) · [archiving](docs/CLOSURE.md) · [channel rules](docs/CHANNEL-RULES.md) · [dynamic enrollment](docs/DYNAMIC-ENROLLMENT.md) · [session titles](docs/SESSION-TITLES.md) · [cache-parity fork](docs/CACHE-PARITY-FORK.md) · [reload recovery](docs/RELOAD-RECOVERY.md) · [Telegram](docs/TELEGRAM.md) · [coverage](docs/COVERAGE.md)

## 📄 License

[MIT](LICENSE)
