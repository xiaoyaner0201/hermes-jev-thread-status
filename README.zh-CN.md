<div align="center">

# 🏷️ hermes-jev-thread-status

**让 Discord 子区列表变成任务看板：Hermes 干活的每个子区，标题前都挂着实时状态 `[执行中]` → `[需反馈]` → `[已完成]`，由 TypeSafe Jev 根据实际发生的事判断。**

[English](README.md) · 简体中文

![License](https://img.shields.io/badge/license-MIT-blue) ![Hermes](https://img.shields.io/badge/Hermes-v0.22.2-8A2BE2) ![Jev](https://img.shields.io/badge/classifier-TypeSafe%20Jev-0F9D9A) ![Discord](https://img.shields.io/badge/Discord-threads-5865F2) ![Telegram](https://img.shields.io/badge/Telegram-forum%20topics-26A5E4) ![Tests](https://img.shields.io/badge/tests-1078%20passed-2E8B57) ![Status](https://img.shields.io/badge/status-early-orange)

</div>

<p align="center"><img src="docs/images/banner.zh-CN.jpg" width="860" alt="小机器人给子区单据盖章：执行中、需反馈、已完成，完成的单据滑进归档箱"></p>

---

在 Discord 里用 [Hermes Agent](https://github.com/NousResearch/hermes-agent)，活会散在几十个子区里。频道列表只有标题，看不出哪些还在跑、哪些在等你、哪些已经做完。

这个插件在每个子区标题前面挂一个简短状态，列表本身就能回答这个问题。下面是在示意服务器里的一次真实运行：

<p align="center"><img src="docs/images/screenshot.zh-CN.png" width="860" alt="Discord 侧栏里的子区标题分别是 [已完成]、[等外部]、[需反馈]、[执行中]、[长期跟踪]、[待阅读]。打开的子区里，用户请求起草上架说明，请求一到子区就改成 [执行中]；回复里把决定交回给用户后，改成 [需反馈]。"></p>

请求一到，子区立刻变成 `[执行中]`。回复最后把一个决定交回给用户，Jev 就把它改成 `[需反馈]`。两次改名都按 Discord 的原样记在子区里。方括号里的词由你自己定。

## ✨ 特性

- **🏷️ 状态自己定**
  - 在 YAML 里写一组状态：显示文字加一句说明
  - 每个状态写明哪些事件能选它：用户新消息（立即设置）、工具结果或回复（交给 Jev 判断），或 `/stop` 这样的命令
- **🧠 由 Jev 判断，不占主模型**
  - 每批证据只发一次很小的 Jev 请求，从允许的状态里选一个，或者选 `NO_CHANGE`
  - 置信度 ≥ 0.9 才改，拿不准就保持原样
- **✏️ 标题跟着话题走（可选）**
  - Jev 只判断标题是不是已经不贴切
  - 需要改时，由主模型在当前会话的一个短分支里起名，复用已缓存的提示前缀
  - 你手动改过的名字不会被覆盖
- **🗄️ 谨慎归档（可选）**
  - 某个状态可以在延迟后自动归档子区
  - 前提是两次独立的 Jev 判断、核验过的最终消息、没有未完成的工作，而且子区里没有新动静
  - 一有新活动就取消，必要时重新打开
- **🧭 每个频道一套规则**：PR 频道用 `[等外部]`，资讯频道用 `[待阅读]` 和 `[长期跟踪]`
- **⏱️ 照顾限流**：Discord 每个子区十分钟只能改名两次。插件按子区记账，只保留最新状态，晚点再写，不狂刷接口
- **💬 Telegram 论坛话题** 用同一套引擎（只改名）
- **🔒 默认关闭**：装上之后什么都不会变，直到你启用并列出它能管理的频道；可信 kickoff 绑定也默认关闭，必须明确配置发送者 ID 和插件 ID。

## 🗺️ 工作原理

```mermaid
flowchart LR
    U["💬 用户消息"] -->|"直接设置"| S
    T["🔧 工具结果"] --> J
    R["🤖 可见回复"] --> J
    J["🧠 TypeSafe Jev<br/>选一个状态或 NO_CHANGE"] -->|"置信度 ≥ 0.9"| S["状态"]
    S --> Q["⏱️ 改名额度<br/>10 分钟 2 次，只留最新"]
    Q --> D["🏷️ Discord 子区标题"]
    J -. "标题过时了？" .-> F["✏️ 主模型在缓存分支里<br/>起新名字"]
    F --> Q
    S -. "可自动归档的状态" .-> A["🗄️ 延迟归档<br/>双重确认，有动静就取消"]
```

## 🚀 快速开始

**1. 安装并保存 Jev key**

```bash
hermes plugins install xiaoyaner0201/hermes-jev-thread-status
hermes config set TYPESAFE_API_KEY <你的 key>
```

**2. 写好状态**（复制 [`examples/discord.yaml`](examples/discord.yaml) 再改）

```yaml
auto_title: true
triggers: {user_message: true, tool_message: true, assistant_message: true}
prefixes:
  - display: "[执行中]"
    description: "正在处理本区请求。"
    triggers: {user_message: direct, tool_message: jev, assistant_message: jev}
  - display: "[需反馈]"
    description: "下一步需要用户回答、审阅或亲自操作。"
    triggers: {assistant_message: jev}
  - display: "[已完成]"
    description: "约定事项已完成并交代了结果。"
    triggers: {assistant_message: jev}
    auto_close: true
    auto_close_delay_seconds: 180
```

**3. 在 `config.yaml` 里给频道打开**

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
          enroll_parents: ["<父频道 ID>"]   # 这些频道下的子区由插件管理
          kickoff_trusted_user_id: "<可信 Discord 用户 ID>"  # 可选；留空即关闭 kickoff 绑定
          kickoff_plugin_id: "<可信 kickoff 插件 ID>"        # 可选；与发送者 ID 配套
          archive_enabled: false           # 先看状态靠不靠谱，再打开归档
```

**4. 重启网关，开一个新会话。** 状态列表只在冻结的 system prompt 里注入一次，已有会话仍用旧提示。

> [!TIP]
> 重启前可以先离线检查配置，这两条命令都不联网、不读密钥。
> ```bash
> hermes thread-status validate --config /absolute/path/to/discord.yaml
> hermes thread-status doctor --config /absolute/path/to/discord.yaml --operations /absolute/path/to/operations.yaml
> ```

Discord 机器人在这些频道里需要 **管理子区（Manage Threads）** 权限。每个频道用不同状态的写法见 [`examples/channel-rules.yaml`](examples/channel-rules.yaml)，全部开关见 [`examples/operations.yaml`](examples/operations.yaml)。

## ⚙️ 环境要求

| | |
|---|---|
| Hermes Agent | v0.22.2 线，基于 `bf4cf32` 开发和测试（tag [`hermes-v0.22.2`](https://github.com/xiaoyaner0201/hermes-jev-thread-status/releases/tag/hermes-v0.22.2)） |
| Python | ≥ 3.11，依赖 `httpx>=0.28,<0.29`、`PyYAML>=6,<7`；Discord 部分用 Hermes 自带的 `discord.py` |
| Jev | TypeSafe API key，放在 `TYPESAFE_API_KEY` |
| 系统 | POSIX，在 macOS 上测试 |

## 🔍 哪些数据会离开本机

| 去向 | 发送内容 |
|---|---|
| **Jev**（api.typesafe.ai） | 打开 `jev_enabled` 后，发送本轮的有限摘录：用户请求、相关工具批次、可见回复和上一个状态。Bearer token、`key=value` 形式的密钥和邮箱地址会尽力脱敏，但这不是密钥扫描器。12 秒截止，不重试，响应上限 64 KiB，不走代理、不跟随重定向。 |
| **你的模型服务商** | 起标题时在当前会话已用的路由上开一个分支：缓存前缀加一条简短指令，不写入会话记录。 |
| **Discord / Telegram** | 读取和修改子区名称；开启归档后还会归档和取消归档。 |
| **本地磁盘** | `<HERMES_HOME>/plugin_data/discord-thread-status/` 下的一个小 SQLite 数据库和 `status.json`。 |

## ⚠️ 已知限制

> [!WARNING]
> 有三个功能用到了 Hermes 内部接口。每处都锁定了版本，对不上就自动关掉，但它们都不是公开的插件 API，所以升级 Hermes 后，相关功能可能在插件跟进之前停用。状态前缀照常工作。

1. **热重载和断线恢复**：读取网关内部的 runner 和 adapter 对象，让插件热重载后能重新挂上。会校验四个宿主文件的 SHA-256，不一致就不动作（v0.22.7 上已不一致）。冷启动不受影响。
2. **起标题**：用宿主内部的 cache-parity fork（`agent.background_review.build_cache_parity_fork` 及相关函数）。加载时检查签名，对不上就关掉 `auto_title`。
3. **读取 Jev 密钥**：通过 `agent.secret_scope` 读 `TYPESAFE_API_KEY`，多 profile 网关里每个 profile 用自己的 key。

另外：

- Hermes 目前不为自己的回复提供送达回执，所以这类子区不会自动归档；通过可信发布器 API 上报的消息可以。
- 会话忙的时候插进来的消息不做分类，只用来取消过期的判断。
- 状态选得准不准，取决于你写的说明。真实的 Jev 准确率、高负载下的 Discord 限流和缓存命中率，测试都没有测量。
- Telegram 只在模拟环境里跑过。

能去掉这些耦合的公开 hook 提议见 [docs/REQUIRED-HOST-SEAMS.md](docs/REQUIRED-HOST-SEAMS.md)。

## 🧪 测试

```bash
"$HERMES_PYTHON" scripts/test.py --host "$HERMES_SOURCE"   # 针对 bf4cf32 的 Hermes checkout 跑全量
"$HERMES_PYTHON" scripts/test.py                            # 只跑纯库测试
"$HERMES_PYTHON" scripts/package.py                         # 构建并校验 wheel
```

在 `bf4cf32` 上 1078 个测试全部通过。测试用任务内独立的 `HOME`、`HERMES_HOME`、`TMPDIR`，只允许本机回环网络，从不读真实密钥。宿主测试会真实启动 `python -m gateway.run` 和真实的 `discord.py`，连到本地模拟的 Discord 和模型服务。

## 📁 目录

```text
thread_status/   插件本体：引擎、Jev 客户端、改名调度、归档、Telegram、命令行
examples/        状态列表、按频道规则、运行开关
docs/            设计说明，以及插件需要宿主提供的 hook
scripts/         测试入口、打包、宿主测试用的模拟 Discord
tests/           70 个测试模块
```

延伸阅读：[行为细节](docs/BEHAVIOR.zh-CN.md) · [触发规则](docs/TRIGGERS.md) · [归档](docs/CLOSURE.md) · [按频道规则](docs/CHANNEL-RULES.md) · [动态登记](docs/DYNAMIC-ENROLLMENT.md) · [会话标题](docs/SESSION-TITLES.md) · [缓存分支](docs/CACHE-PARITY-FORK.md) · [重载恢复](docs/RELOAD-RECOVERY.md) · [Telegram](docs/TELEGRAM.md) · [测试覆盖](docs/COVERAGE.md)

## 📄 许可证

[MIT](LICENSE)
