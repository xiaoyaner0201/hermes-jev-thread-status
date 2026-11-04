# hermes-jev-thread-status

[English](README.md) · **简体中文**

![小机器人给子区单据盖章：执行中、需反馈、已完成，完成的单据滑进归档箱](docs/images/banner.zh-CN.jpg)

给 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 用的 Discord 子区状态标题插件，由 Jev 判断状态：`[执行中]` → `[需反馈]` → `[已完成]`，标题随话题自动更新，完成后延迟归档。

插件盯着 Hermes 干活的任务子区，在每个子区标题前面维护一个简短的状态前缀，频道里的子区列表看起来就像一块看板。状态由 [TypeSafe Jev](https://typesafe.ai) 根据这一轮实际发生的事情判断：用户的请求、工具结果和可见回复。可选地，话题真的变了时由主模型顺手刷新标题的业务部分；完成的子区可以按状态设定的延迟自动归档。也支持 Telegram 论坛话题。

```text
#开源上游
├─ [执行中] 修复网关断线重连后的换绑
├─ [需反馈] 文档：插件目录提交说明
├─ [等外部] 流式重试 PR 等上游审核
└─ [已完成] v0.4 发布说明
```

<!-- 这里之后会换成真实的 Discord 截图。 -->

## 能做什么

- **状态词汇自己定。** 在 YAML 里写好状态（显示文字 + 一句说明），并指定哪些事件可以选它：用户新消息（`direct`，立即设置）、工具结果或助手回复（`jev`，交给 Jev 判断），或者 `/stop` 这样的字面命令。
- **由 Jev 判断，不占主模型。** 每批证据只发一次很小的 Jev 请求，从允许的状态里选一个，或者选 `NO_CHANGE`。置信度 ≥ 0.9 才改状态，拿不准就保持原样。
- **业务标题跟着话题走（可选）。** Jev 只判断标题是不是已经不贴切；需要改时，由主模型在当前会话的一个短 fork 里起名，复用已缓存的提示前缀。人手改过的标题会被尊重，不会被覆盖。
- **保守归档（可选）。** 某个状态可以设 `auto_close: true` 和延迟。归档要同时满足：两个独立的 Jev 判断、经过核验的最终消息、没有未完成的工作、计时到期前子区里没有新动静。有新活动就取消，必要时重新打开。
- **按父频道分组规则。** 不同父频道可以用不同词汇，比如 PR 跟踪频道有 `[等外部]`，资讯频道有 `[待阅读]`。
- **照顾限流。** Discord 每个子区十分钟只能改名两次左右。插件按子区记账，只保留最新状态，晚点再写，不会狂刷请求。
- **Telegram 论坛话题** 复用同一套引擎（只改名，不归档）。

默认全部关闭。装上插件不会改动任何东西，直到你显式启用并列出它可以管理的频道。

## 环境要求

- Hermes Agent v0.22.2 线，基于提交 `bf4cf32` 开发和测试。在更新的版本上使用前，请先看[已知限制](#已知限制)。
- Python ≥ 3.11，依赖 `httpx>=0.28,<0.29`、`PyYAML>=6,<7`。Discord 部分使用 Hermes 自带的 `discord.py`。
- Jev 需要 TypeSafe API key，放在 `TYPESAFE_API_KEY`。
- Discord 机器人在被管理的频道里需要 *管理子区（Manage Threads）* 权限，用来改名和归档。
- POSIX 系统（在 macOS 上测试）。

## 安装

```bash
hermes plugins install xiaoyaner0201/hermes-jev-thread-status
```

也可以直接克隆到插件目录，作为目录插件使用（入口：根目录 `plugin.yaml` + `register(ctx)`）。wheel 包同样提供 `hermes_agent.plugins` entry point。

把 Jev key 和当前 profile 的其它密钥放在一起：

```bash
hermes config set TYPESAFE_API_KEY <你的 key>
```

## 配置

1. 复制 [`examples/discord.yaml`](examples/discord.yaml) 并按需修改状态。按父频道分组的写法见 [`examples/channel-rules.yaml`](examples/channel-rules.yaml)。
2. 启用插件并指定词汇文件：

```yaml
plugins:
  enabled: [discord-thread-status]
  entries:
    discord-thread-status:
      settings:
        vocabulary_file: /absolute/path/to/discord.yaml
        operations:
          enabled: true
          title_updates: true          # 允许改子区标题
          jev_enabled: true            # 把最小化、脱敏后的本轮证据发给 Jev
          enroll_parents: ["<父频道 ID>"]   # 这些频道下的子区由插件管理
          exclude_threads: []
          archive_enabled: false       # 先观察状态是否靠谱，再打开归档
          normalize_context: false     # 可选：构建会话上下文前去掉状态前缀
          telegram:
            enabled: false
```

3. 重启网关并开启新会话。词汇只在冻结的 system prompt 里注入一次，已有会话仍用旧提示。

离线检查配置（不联网、不读密钥）：

```bash
hermes thread-status validate --config /absolute/path/to/discord.yaml
hermes thread-status doctor --config /absolute/path/to/discord.yaml --operations /absolute/path/to/operations.yaml
```

一个最小词汇示例：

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

## 哪些数据会离开本机

- **Jev（api.typesafe.ai）。** 打开 `jev_enabled` 后，每次判断会带上 `TYPESAFE_API_KEY`，发送本轮的有限摘录：用户请求、相关工具批次、可见回复和上一个状态。Bearer token、`key=value` 形式的密钥和邮箱地址会尽力脱敏，但这不是密钥扫描器。不重试，12 秒截止，响应上限 64 KiB，不走代理环境变量、不跟随重定向。
- **你的主模型服务商。** 标题生成是当前会话的一个 fork，走会话已经在用的同一条模型路由。它回放会话前缀（这样才能命中缓存），再加一条简短指令，不写入会话记录。
- **Discord / Telegram。** 读取和修改子区名称；开启归档后还会归档和取消归档。
- **本地状态。** `<HERMES_HOME>/plugin_data/discord-thread-status/` 下的一个小 SQLite 数据库和 `status.json`。

## 已知限制

插件有三处用到了 Hermes 内部接口。每处都锁定版本、不匹配就关闭对应功能，但它们都不是公开的插件 API，所以升级 Hermes 后，相关功能可能在插件跟进之前自动停用：

1. **重载 / 断线恢复**：读取网关内部的 runner 和 adapter 对象，让插件在热重载后能重新挂上。会校验四个宿主源文件的 SHA-256，不一致就什么都不做（v0.22.7 上已不一致）。冷启动接线不受影响。
2. **标题生成**：用宿主内部的 cache-parity fork（`agent.background_review.build_cache_parity_fork` 及相关函数），让主模型在缓存前缀上起名。加载时检查签名和内部名称，不匹配就关掉 `auto_title`，状态前缀照常工作。
3. **读取 Jev 密钥**：通过 `agent.secret_scope` 的函数读取 `TYPESAFE_API_KEY`，在多 profile 环境下绑定插件自己的 profile，其中还用到一个内部的 launch-profile 函数。

其它限制：

- Hermes 目前不为自己的回复提供“最终送达”回执，因此这类子区的自动归档保持关闭；通过可信发布器 API 上报的消息可以正常归档。
- 会话忙碌时插入的追问不做分类，只用来取消过期的判断。
- 分类效果取决于你写的状态说明。真实的 Jev 准确率、高负载下的 Discord 限流和缓存命中率，测试套件都没有测量。
- Telegram 支持只在模拟环境里跑过。

详见 [docs/REQUIRED-HOST-SEAMS.md](docs/REQUIRED-HOST-SEAMS.md)（能消除这些耦合的公开 hook 提议）、[docs/CACHE-PARITY-FORK.md](docs/CACHE-PARITY-FORK.md)、[docs/RELOAD-RECOVERY.md](docs/RELOAD-RECOVERY.md)、[docs/COVERAGE.md](docs/COVERAGE.md)。

## 开发

```bash
"$HERMES_PYTHON" scripts/test.py --host "$HERMES_SOURCE"   # 针对 bf4cf32 的 Hermes checkout 跑全量测试
"$HERMES_PYTHON" scripts/test.py                            # 只跑纯库测试，宿主测试跳过
"$HERMES_PYTHON" scripts/package.py                         # 构建 wheel 并在 .artifacts/ 中校验
```

测试入口会构造干净环境（任务内独立的 `HOME`、`HERMES_HOME`、`TMPDIR`），只允许本机回环网络，从不使用真实密钥。宿主测试会真实启动 `python -m gateway.run` 和真实的 `discord.py` SDK，连接本地模拟的 Discord 与模型服务。

更多文档：[行为细节](docs/BEHAVIOR.zh-CN.md)、[触发规则](docs/TRIGGERS.md)、[收尾与归档](docs/CLOSURE.md)、[按频道分组](docs/CHANNEL-RULES.md)、[动态登记](docs/DYNAMIC-ENROLLMENT.md)、[会话标题](docs/SESSION-TITLES.md)、[上下文规范化](docs/CONTEXT-NORMALIZATION.md)、[Telegram](docs/TELEGRAM.md)、[来源说明](docs/PROVENANCE.md)。

## 许可证

MIT，见 [LICENSE](LICENSE)。
