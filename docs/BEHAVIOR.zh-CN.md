# 行为细节（中文）

本页是 README 的技术细节补充：实现边界、默认值、配置约束、归档门槛、发布器 API 与测试方式。入门请先看 [README.zh-CN.md](../README.zh-CN.md)。

这是锁定宿主版本上能安全实现的子集，标题 fork 使用锁定版本的宿主内部接口。冷路径和同一 agent 的连续复用 turn 已接通；canonical 成功 /stop 可选择暂停。Jev 先分类，结构有效但低置信的状态可在统一 tail 中进行一次同归属歧义判定，与需要的标题生成合并。Discord 业务标题不再因 SessionDB 的 llm→llm 保护而被禁用；原生行不能改时报告部分成功。CLI/TUI 自动标题接线未实现，原生最终投递证明仍缺失。可选 normalize_context 现利用已有 pre_gateway_dispatch 在上下文 pin 之前去除精确识别的状态前缀，不修改宿主；范围与影响见 docs/CONTEXT-NORMALIZATION.md，其它缺口见 docs/REQUIRED-HOST-SEAMS.md。

标题生成：PluginLlm 标签路由仍完全禁用；NativeTitles 现使用精确弱绑定 live parent 的 build_cache_parity_fork，显式 task_cfg={}，保留父会话已有缓存前缀，只追加一条用户指令。Jev 只判断是否需要改名，当前主模型写名字；歧义 status/title 共用一个 fork。缺失或不匹配父 agent、宿主 ABI 不兼容、routed/route 漂移均请求前拒绝，无 one-shot/provider fallback。完整历史只回放到同一绑定路由，非 Jev 最小证据；20 秒截止、硬中断、有界 join、旧 revision 禁写。详见 docs/CACHE-PARITY-FORK.md，包括宿主工具 whitelist 传播缺口的额外防护、TLS/extra_headers 重读残余风险及升级要求。真实缓存命中率未做测量。

插件生命周期现增加仅默认 launch profile Discord 的 reload recovery：在宿主同名 force rediscovery 关闭旧消费者、又因原生工厂去重跳过新实例时，只读证明 owner home/profile/adapter/client/loop 后，在原 native.loop 复用自己的启动路径。实际 Store 锁冲突有界交接，恢复任务可随 unload/disable 取消；不改 Hermes core 或 wired set、不新建 bot。内部源码 ABI 锁定、不兼容则恢复 no-op，冷启动入口保留。断线后的可信 hook 可再次尝试，但不重放启动前 admission；详细诊断、截止和验收范围见 docs/RELOAD-RECOVERY.md。

## 安全默认值与配置

状态词汇沿用 examples/discord.yaml 的 triggers + prefixes，支持同级 auto_title（严格 bool，省略=false，示例配置显式 true）。会话业务标题与状态前缀/auto_close 相互独立，不涉及视频文件或发布元数据。所有未配置的全局事件为 false，局部事件为 off，command_list 为 []，auto_close 为 false。auto_close=true 必须显式提供非负整数延迟，拒绝 bool。

可选 channels 按 Discord 父频道选择独立规则：每项 parents 为非空且全局唯一的 ID 字符串列表，name 仅作标签；auto_title/triggers/prefixes 存在则整体替换顶层值，省略则继承，不做 deep merge。最多 64 组、合计 200 个 parent ID。每套有效 Config 有独立 revision，修改 A 不撤销未变化 B 的 pending/关闭候选；未映射线程及 Telegram 使用默认。所有组 displays + 所有权历史只授予全局识别，不授予全局删除：channels 模式逐次识别最长开头标签，仅在线程有效组或同线程已验证证据授权时删除，未授权长标签不能退回删除其较短子串。跨组移动不叠加旧状态的保证仅在该线程已验证所有权仍被保留时成立（每线程 16 标签、1024 线程 FIFO）；淘汰后移动线程可能叠加旧标签，但不会因此删除外来标签。不允许借其它组的命令或候选更新状态。详见 docs/CHANNEL-RULES.md，完整示例为 examples/channel-rules.yaml。

Discord 冻结 system prompt 仍只有一节：无 channels 时保持 v0.2.1 原 bytes；有组时追加按 parent 排序的固定 name/parents/display:description 清单，总预算仍为 4000 字符，超出拒绝注册。宿主 frozen_info 没有 thread，不能按消息切换提示；修改 channels 后重新注册并建立新会话只改变一次提示（可能一次 cache miss），不是逐消息变化。Telegram 提示不含 Discord addendum。

无 channels 的 v0.2.1 等价性只有一个刻意例外：validate_generated / tail 在两种模式都拒绝任意位置包含全局已识别标签的模型业务标题（字面包含，包括正文/结尾），保留原 identifier_lost 检查；不受线程删除权限影响，只会多拒绝模型输出。prompt bytes、revision、Jev payload 和无 channels 的原字面删除序列均不变。

安装/适配设置单独位于 examples/operations.yaml，所有操作默认关闭，目标列表为空，没有默认密钥路径，也不读取其它 profile。静态 enrollments 保留 thread/guild/parent/task 显式登记；可选 enroll_parents 按父频道允许列表，在首个可信 gateway 事件及 peer GET 验证之后动态登记新任务线程，exclude_threads 禁止指定线程自动加入。标题或模型文字不能授予资格。动态线程固定 keep_open=true，永不自动归档；资格只在内存，重启后下个可信事件重新登记。详见 docs/DYNAMIC-ENROLLMENT.md。POSIX 平台（在 macOS 上验证），Python >=3.11，依赖 httpx>=0.28,<0.29、PyYAML>=6,<7；原生接线使用宿主的 discord.py。

Hermes 配置的独立插件设置形状（仅说明，不代表已经应用）：

    plugins:
      enabled: [discord-thread-status]
      entries:
        discord-thread-status:
          settings:
            vocabulary_file: /absolute/path/to/discord.yaml
            operations:
              enabled: false
              title_updates: false
              jev_enabled: false
              normalize_metadata: false
              normalize_context: false
              archive_enabled: false
              exclusive_archive_writer: false
              enrollments: []
              enroll_parents: []
              exclude_threads: []
              publishers: {}
              telegram:
                enabled: false
                enroll_chats: []
                exclude_topics: []

使用目录插件时需要 in-process 模式，入口是根目录 plugin.yaml + register(ctx)。也支持 wheel 的 hermes_agent.plugins entry point。不要把 scripts/synthetic_site 放进真实运行环境的 PYTHONPATH。

Telegram forum topic 接口适配见 docs/TELEGRAM.md：复用同一状态/Jev/主模型 cache-parity fork/tail/stop 引擎，独立注册只观察的 PTB handler。默认关闭、chat 允许列表为空；enroll_chats 必须用负数的字面字符串（如 "-1001234567890"），exclude_topics 用完整 "telegram:-1001234567890:23"，不接受裸 topic ID。只支持 is_forum supergroup 的非 General topic，DM topics 不登记。Telegram 没有 getForumTopic，名称只来自 service message 和成功 edit 回执；启动后尚未观察名称时保留 pending、不猜业务名。外部/native 改名保留其业务名，只重新附加状态。Telegram 不归档、不注册元数据 normalization，也没有实测真实机器人；Discord 原有 ID、状态路径、GET 和 2/600 秒预算不变。

配置策略在加载时冻结，动态线程成员资格则在插件 loop 内维护：最多 1024 个动态线程，LRU 只淘汰无 admission/rename/tail/closure 工作且无未过期改名预算/退避的空闲线程。父频道/排除列表分别最多 64/512 个字面十进制字符串 ID，拒绝 bool、重复 ID、静态登记与排除重叠。动态加入仅支持 type 11/12 且已知 text/news parent，forum/media/未知 parent、归档/锁定/无权限/跨 guild 均拒绝；不支持 type 10。report 的 dynamic_threads 只新增数量，不新增私有线程 ID 列表。主模型提示通过 register_system_prompt_section 固定注入，不逐轮修改历史。修改词汇后需重新加载插件并开启新会话，不能声称已修复既有会话的旧缓存。冻结宿主单个 section 限额为 4000 字符，超过会明确拒绝启用，不静默截掉词汇。

## 实际行为

- 命令与 direct 按数组首个匹配，命令不回落到 user_message。Jev 使用本事件所有允许项 + NO_CHANGE。
- 现有标题只删除开头字面标签：channels 模式先识别全局最长 token，再检查逐线程删除权限；每次删除后重新识别，遇到外来 token 立即停止。无 channels 仍使用 v0.2.1 的 config displays + 全局 owned 字面删除序列。业务方括号、编号和人工改名保留；模型生成标题另受上述全局任意位置标签拒绝门槛约束。标题按不超过 100 UTF-16 单元保守截断。
- 一个 trailing coordinator 合并 human/tool/assistant 到最新证据 revision，finalization 只 join，不另调一次模型。每目标最多一个 tail assessment 和一个最新 pending follow-up，每 native session 最多一个 fork；不同目标不被旧 fork 阻塞。同步 fork 在专用线程运行，取消请求也离开 event loop；direct 用户状态不等待旧模型。语义标题和前缀合成一个串行 PATCH+GET，手改、stop/reset/config、新工作使旧结果失效。
- 所有新活动仍立即撤销旧关闭授权；统一判断的 event/phase/visible evidence、模型 context、title target 和 receipt 则只取最新允许事件。关闭的工具触发不会借助手候选成为主证据，也不会挤掉允许 final 的回执；只有关闭事件时零语义调用。独立的当前用户请求仍可作为任务背景，触发开关不是秘密检测器。
- 前缀所有权不等于业务改名权。首次业务 provenance 只来自与当前 Discord base 匹配的可信 native snapshot，或已授权且独立 GET 验证的业务标题写入；prefix-only（包括无变化分支）不创建业务指纹。已有业务基线不因前缀更新或人工改名而被替换，重启也不收编未拥有的人类标题。
- Jev 固定 POST https://api.typesafe.ai/v1/systemone，model=jev-latest；只读取当前宿主 secret scope 中的 TYPESAFE_API_KEY。httpx 连接复用、禁用代理环境继承和重定向、12 秒总截止、64 KiB 响应上限；失败/超时/格式错误不重试、不调用普通模型补救。只有结构完全有效但 status confidence<0.9 才可进行一次同 session/runtime 的普通模型有限状态判定；不是 provider/network fallback，不降低阈值。
- 使用真实 Jev choice/noul questions/answers 协议。Jev 状态接受阈值仍为 >=0.9；低置信状态不会丢弃独立有效的 rename/complete/close。一次歧义判定仅返回严格有限 status 和可选同请求 title，未知保留原状态并记诊断；不授权关闭。两个独立 noul 判断分别达到 >=0.9 才可能关闭。NaN、Infinity、重复 JSON 键、缺字段和错误选择均不放行。
- Jev 只接收最小当前请求/相关工具批次/可见回复片段，明确标注截断、脱敏、缺失与合并。脱敏是 bearer、key-value、email 的尽力处理，不保证识别任意秘密；发送到 Jev 须显式启用 jev_enabled。主模型 fork 则回放父会话完整保留前缀以维持缓存一致性，不改写已有历史；插件不将其另存为 transcript。
- 原生 post_gateway_admission 只接收宿主已准入的冷路径，还会 GET 精确消息确认非机器人身份；SDK 新人类消息、编辑、interaction 只取消旧关闭/旧判定，不证明 Hermes 已接下任务。内部通知不当新人类工作。
- pre_llm_call 自动校验原始 source ContextVars、context-bound 实际 agent 的 session/turn/task/key、profile/scope 与已验证 admission。复用 turn 的 raw session ID 可为空，但非空不匹配仍拒绝；不借 env、child、内部通知或旧代次。tool/完整 stage/final 进入统一判断，但不是投递回执。成功 running stop 的精确 effect label 可匹配 bare /stop；更早的参数限定规则未知时不穿透，pending/background-only/noop 不冒充成功。reset 只失效 old/new session 映射目标，未知不冻结其它线程。
- normalize_context（严格 bool，默认 false）独立于 normalize_metadata：在 pre_gateway_dispatch 只替换 event.source 的副本，保留路由、鉴权及其它插件注解。在静态/动态 scope，或 enroll_parents 下尚未登记且未排除的线程上，使用 native SDK 缓存验证完整路径及线程名后，按同一全局最长识别 + 逐线程权限策略去掉开头字面前缀（无 channels 保留旧序列）；业务括号、`#123` 和 `/` 保留。不访问 SQLite、不 fetch、不改正文、不授予准入。未知 suffix/parent、空业务名或异常不改事件并计有界诊断。同一业务名的状态切换可得到相同 pin key、渲染 bytes 和复用同一 pin；真实业务名变化仍刷新。首次启用可能刷新一次；没有真实缓存命中率保证。
- 既有 normalize_metadata 默认仍关闭，和 normalize_context 一样区分全局识别与逐线程删除权限：Chat、Responses、Anthropic 的晚期 llm_request 只改 Current Session Context 中 Source 和 origin 的标题位置，不能撤回已发生的 gateway pin 变化。两选项均不改显式 provider key、不做 generated-key 修复。normalize_context 还会影响后续 session display_name/origin、cron label、/sethome 名称及其它 source 消费者；不是仅在模型 payload 中隐藏显示。完整宿主消费者审计见 docs/CONTEXT-NORMALIZATION.md。

## 归档边界

归档必须同时满足：具体 task 子区登记、非 keep_open、有效状态的 auto_close、两个独立语义判断、可信最终消息 GET 回执，以及本任务归属的 fresh active/unconsumed/unanswered 均为零。不要求通用外部台账：受信任 scoped snapshot 可用 observed_through=None，此时任何后续未知 bot 活动都会取消/恢复候选。原生最终投递结果仍不可观察，且原生 scoped work connector 本轮未安装，因此原生自动归档关闭；标题更新不依赖该门槛。

候选持久保存消息边界、配置版本、代次和 due=实际投递/编辑时间+该前缀延迟。到期分页检查、权限/锁/工作事实复检；归档 PATCH 只有 archived=true，再独立 GET。新活动或在途写入失效时会恢复 archived=false，并回读；已归档候选观察 45 分钟。Discord 没有跨消息/PATCH 原子事务，不能承诺零竞态。

重启后的 pending 候选保留为需重新认证，不直接执行；writing 不确定写入会保守尝试重新打开；达到重试上限的不确定写入以 blocked 状态保留，不能显示已归档，也不会无限重试。插件状态 DB 有单写入者文件锁，但其它归档脚本不认识此锁。exclusive_archive_writer 必须在外部完成旧写入者交接之后才可断言为 true；不要同时启用两个归档写入者。

## 可信发布器 API（已经实现，不等于消费者已接通）

库提供 Publisher.delivered；原生运行实例提供 runtime.publisher(name)。仅供受信任、已登记的本地 Python 调用者在拥有运行实例的 loop 内调用，不是模型工具、未认证 HTTP 服务或从工具文字读取的 trust=true。发布器名字和 bot/webhook author ID 必须显式登记在 operations.publishers。

    handle = runtime.publisher("approved-publisher")
    accepted = await handle.delivered(
        thread=thread_id, task=task_id, message=actual_message_id,
        generation=current_generation, body=exact_visible_body, phase="final",
    )

该函数 GET 精确消息，核对 author、bot、正文和 Discord 的真实投递/编辑时间；阶段回复使用 phase="stage"，不能启动归档。目前只支持单条不超过 8000 字符的精确正文；拆消息、媒体或流式合并回执须由上游明确适配，未知则拒绝。代码调用者可安装独立 facts_provider，返回 runtime.work_facts(task, ledger_revision, active, unconsumed, unanswered, keep_open, observed_through)，或返回 None 表示未知；不要从模型输出构造台账事实。回调必须是非阻塞同步函数或有界 async 函数。

Publisher 在 consumer 内按 publisher/thread/message 保存最新验证时间、正文指纹和语义 revision（仅内存，最多 1024 个身份，达到上限拒绝新身份，不淘汰排序依据）。较旧 GET 完成和同时间冲突正文拒绝；A→B→A 的较新编辑仍是新证据，立即撤销旧关闭语义。相同正文重试及 stage→final promotion 不增加 Jev/标题生成调用；可选 native session/turn 身份不改变这些规则。

原生生产接线不依赖手工 bind_turn。NativeTitles 使用 SessionDB 公共 API，以真实 session_id 操作并回读行，不使用 user setter 或 SQL 绕过。普通模型不能仅凭 ctx.llm 的 provider/model override 保证具体端点/账号归属；该路径仍零 dispatch。新的宿主内部 fork 使用父 agent 已绑定 runtime，插件不读取原始 key 或自建私有 LLM client；宿主升级必须重新验签名和语义；若部署里还有独立的后台标题写入者，需操作者先完成交接。CLI/TUI 自动接线未实现；通用 helper 测试不是该能力的交付证明。

插件不连接任何外部定时任务、工作流或其它标题写入者。跨进程发布器需要经认证/单写入者的消费者适配；插件不开启收据服务器或定时任务。

## 本地验证与隔离 smoke

以下命令均在仓库根执行。解释器必须显式选定已有测试依赖的 venv；测试入口会清空继承环境，只构造 task-local HOME/HERMES_HOME/TMPDIR，设置 HERMES_DISABLE_LAZY_INSTALLS=1。所有测试网络限于 loopback，网关子进程亦有禁止外网的 tripwire。不会使用真实 key。

    "$HERMES_PYTHON" scripts/test.py --host "$HERMES_SOURCE" --log final-tests.log
    "$HERMES_PYTHON" -I -B scripts/test_current_host.py
    "$HERMES_PYTHON" -I -O -B scripts/test_current_host.py tests/test_reload_lifecycle.py tests/test_reload_recovery.py
    "$HERMES_PYTHON" scripts/package.py
    "$HERMES_PYTHON" -m thread_status validate --config examples/discord.yaml
    "$HERMES_PYTHON" -m thread_status doctor --config examples/discord.yaml --operations examples/operations.yaml
    "$HERMES_PYTHON" -m thread_status status --state-dir /absolute/path/to/plugin_data/discord-thread-status

CLI validate/status/doctor 不联网、不发现密钥、不探测生产权限；status 只读本地状态。原生 Hermes 也会注册 `hermes thread-status` 子命令。测试还运行宿主 Plugin Doctor，默认关闭会产生“声明的 hook 未注册”的预期 warning，不是启用了 hook。

scripts/test.py 可省略 --host，只执行纯库测试并明确 skip 宿主测试。指定宿主时会验证 git HEAD 精确等于 bf4cf32dc47f72e937ad8f925a365520c8ef5e74，不 fetch/update，不写宿主。没有调用宿主 run_tests.sh，因为它会预编译整个只读宿主；插件自带干净环境的 runner。

scripts/test_current_host.py 是断线恢复的窄验收入口，用 HERMES_SOURCE 指向宿主 checkout，要求其 HEAD 为 bf4cf32dc47f72e937ad8f925a365520c8ef5e74。测试 sitecustomize 拒绝读取 task HOME/TMPDIR 之外的 .env；只允许测试自己的合成 dotenv fixture，不继承真实凭据。

原生 smoke 实际启动 python -m gateway.run、插件发现与真实 Discord SDK，连接标注为 synthetic 的本地 Discord 和 provider peer，验证拒绝/准入、真实标题 PATCH/GET、可见输出、忙时真实 stop effect、new/reset 失效以及进程组退出。不是 fake ctx 的直接回调测试。冻结宿主收到 SIGTERM 后按其现有策略返回 1，测试同时验证明确的正常 teardown 日志与无进程组残留，不能把此返回码解释为业务完成。

锁定宿主在 smoke 日志里还有与本插件无关的 Group Chat worker NameError(Path)、relay 初始化参数不匹配和长 AF_UNIX 路径 warning，它们不影响 Discord smoke。

wheel 位于 .artifacts/dist/，package.py 只安装到 .artifacts/wheel-install 并从另一 cwd 验证实际安装产物与 entry point，没有全局安装。目录插件的隔离发现安装由测试自动复制到临时 HERMES_HOME。测试日志写到 .artifacts/（git 忽略）。

自动化测试不覆盖真实 Jev 分类准确率、真实 Discord 权限/限流/缓存 usage，以及与其它写入者的交接，合成 peer 测试不能代替这些验收。
