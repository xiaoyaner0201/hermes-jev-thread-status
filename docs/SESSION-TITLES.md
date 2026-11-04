# 会话业务标题与统一尾判断

本页覆盖会话标题（包括 Discord），不是视频发布元数据。

当前安全边界：PluginLlm 标签路由仍拒绝；NativeTitles 现用精确弱绑定 live parent 的宿主内部 cache-parity fork，显式 task_cfg={}。只有同一父 runtime、同一 provider/base_url/api_mode/model 才运行，无 one-shot/fallback。宿主 ABI 不匹配则断开生成与歧义检查并记诊断；Jev/direct/command 和 auto_close 不受影响。详细契约、宿主工具 whitelist 传播缺口及残余升级风险见 CACHE-PARITY-FORK.md。

## 配置与语义

词汇配置只新增同级 auto_title，严格 bool，省略=false。examples/discord.yaml 显式 true；顶层 triggers 仍使用 user_message/tool_message/assistant_message，控制允许的语义事件。auto_title 不控制状态前缀，也不控制 auto_close。命令不触发业务命名。

一个批次只发送一次 Jev 请求。status 使用经 A/B 对比选定的独立中文阶段分类说明，不复用主模型的“不得声称改名/投递”提示；display/description 仍来自同一配置。complete/close/rename 是独立问题，低置信状态不丢弃其它有效答案。Jev 不生成标题，rename>=0.7 才进入业务名生成资格判断（仍须业务投影所有权等既有保护）；等于 0.7 接受。只有结构完全有效但 status<0.9 可额外进行一次同归属有限状态歧义判断；若同批需要改名，status/title 在同一普通模型请求返回。明确 Jev 状态不做该辅助调用；失败/超时/格式错误不触发它。未知保留原状态并显示诊断，不降低状态阈值、不作为归档授权。

rename 独立阈值由 thread_status/jev.py 的 RENAME_THRESHOLD 定义，无新增配置。该阈值来自一组带标注的评估集：应改名样本 p=.72-.93，应保留样本 p=.12-.57，.9 会漏掉一半应改名的情况。这不是生产准确率保证；该评估另有一次整份决策 schema 拒绝，不能用新阈值绕过。status confidence、complete、close 仍为 >=0.9；公开 validate_result(..., threshold=...) 参数及严格/歧义模式保留，threshold 只控制这三项，rename 独立使用 0.7。问题说明/criteria、payload、schema（含概率和容差）、tail/fork 和归档逻辑均未改动；auto_close 按设计维持实际近乎不触发，不调整问题或关闭权限。

Jev 输入仍是已脱敏且有界的当前请求/批次证据，不生成名字。主模型 fork 则原样回放当前 post_llm_call conversation_history（其它触发可用父 live messages），只经 trim_snapshot_for_fork 去掉未完成尾部；不是摘要，不新增 system message。唯一新增 user message 包含指令、choices 和严格 JSON schema。保留父 cached system/tools/reasoning/cache scope；指令不进入真实 transcript。返回短标题仍拒绝空、多行、控制字符、状态前缀、超长、丢失 EP/PR/issue/#编号/数字方括号的结果，不静默截断业务编号。

## 统一尾协调器

thread_status/engine.py + tail.py：每个登记目标只有一个 latest pending snapshot，四个有界槽（human、tool batch、assistant stage、final）。不是三个阶段分别创建 classify/finalize 任务。共享 consumer 只调度每目标一个 tail task，不等待同步 fork；不同目标可以继续。每个 native session 最多一个 fork 在途；后续事件覆盖/合并 pending，旧 revision 结果丢弃，只消费一次最新批次。

去重包含实际 session_id、turn_id、工作代次、词汇配置 revision、native event 身份；同一精确 session/turn 内的助手正文 fingerprint 只用于合并重复生命周期表示，不用于证明路由、用户身份或投递成功。语义 revision 仅新证据递增，前缀渲染/重复 ack 不递增。后续实质 stage 仍可重新判断。drain/finalization 只 join 现有工作，不创建独立最终调用。

新到的可信 final receipt 不会因相同 stage/final 正文被丢弃：只有精确 evidence/generation/config/revision 仍匹配才重用已验证语义结果建立候选，不再调用 Jev/生成器，也不重置已存在计时。Publisher 的 stage/final 按 publisher/message 身份去重；若可信发送方确实持有 native session_id/turn_id，可成对传入作精确关联，插件不从正文猜测该身份。原生最终发送方仍未接通。

Publisher 不是“见过此正文就永远重复”。consumer 按 publisher/thread/message 保留最新 GET 验证表示及编辑时间排序；较新 A→B→A 也产生新语义 revision，旧并发 GET 完成不能倒退当前表示。相同表示的更新时间不改变生命周期 key，stage→final 仍复用语义。所有事件在准入时保留活动失效作用，但 batch 的主 event/phase/visible evidence、context、title session 和 receipt 只选最新允许事件；disabled-only batch 不调用语义模型。任务的当前用户 request 是独立背景，不是用触发开关实现的秘密过滤器。

已认证 human 的 direct 路径不等 Jev，也不被旧在途模型调用阻塞。direct 的有界写任务与语义结果共用每目标写锁；语义标题和选定前缀合成一个 Discord PATCH，随后独立 GET 精确验证。命名生成失败不阻止独立状态更新。专用线程 fork 有 20 秒硬截止；新 revision、stop/reset/config、unload 请求硬中断并最多等待 0.25 秒 join，结果丢弃。非协作 worker 未实际退出时保留 session slot，拒绝第二个 fork，而不阻塞其它目标。每次 teardown 独立尝试父 usage 记录、memory shutdown 和 close；详见 CACHE-PARITY-FORK.md。

部分成功明确分开计数：native_title_verified 与 title_projection_verified，不提供未经两端验证的 synced=true。Discord 预算/退避只延迟远端投影，不延迟本地 SessionDB commit，也不重新生成标题；业务投影重试耗尽记 title_projection_partial。后续人工改名不会被这个旧候选修复覆盖。Discord 没有 compare-and-swap，最后 GET 与 PATCH 之间仍有远端竞态，不能承诺跨系统原子事务。

## Discord 改名预算与 latest-wins 延迟投影

在实际 Discord 测试线程中观察到：一次普通 turn 的 user_message direct [执行中] 与最终 Jev 状态/业务标题已经用掉两次改名；随后 /stop 命中 shared-scope HTTP 429，retry_after 约 122 秒。thread_status/rename.py 的命名常量 RENAME_LIMIT=2、RENAME_WINDOW_SECONDS=600 按每线程滑动窗口限制本插件可能已发出的 name PATCH。调用 peer.rename 前即保守预留一格；超时、取消、响应丢失或 readback 失败都不退还，后续 GET 相等也不退还，只随窗口过期。PATCH 前的 GET 失败不计账。archive PATCH 不参与此预算，closure 代码和关闭权限不改。direct [执行中] 语义仍相同，只是与其它改名共同计数。

预算耗尽或退避期间，每线程只保留一个最新批准的 pending projection，只有一个 consumer-owned deferred task；不把十分钟等待放进共享 consumer、其它线程 tail 或 drain()。等待时不持有写锁。唤醒后按当前状态 display、最新批准的业务 proposal（无 proposal 时使用新 GET 的业务名）重新渲染，并走原有 _write_title 的 GET、permission/scope、archived、expected-name 人工改名保护、有效性检查和独立 GET readback。与远端已相等就不 PATCH。新状态覆盖旧状态，同代次 status-only 更新保留尚未落地的业务 proposal；新的 NO_CHANGE 判断保留已批准状态，不因 assessment revision 前进而丢弃待写。代次/config 失效的未发写入拒绝；新代次 direct 状态仍可取代旧 pending，不继承失效业务 proposal。

一次写路径失败/十秒超时即退避，不再原地重试三次。退避从 120 秒倍增，上限 600 秒；异常若暴露更长的有限 retry_after（秒）则尊重它，不截到 600 秒。窗口与退避都满足才可重试。默认每 episode 最多三次初始失败，记录 rename_failed/rename_attempts_exhausted 后打开有限熔断，保留最新 pending。首次 cooldown 至少 600 秒，到期仅允许一个持写锁、走全部 GET→PATCH→GET 保护的 probe；probe 失败重新打开熔断，cooldown 按 600/1200/2400/4800 秒增长并封顶（更长有限 retry_after 优先）。新事件不得绕过 cooldown 或重置失败计数，但可替换 pending，probe 必须写最新有效意图。成功 readback 或 GET 确认已相等才关闭熔断、重置 episode。旧的永久 blocked 政策不再适用：discord.py 可在内部共享 429 sleep，被插件 deadline 取消时没有 retry_after，三次失败可能都落在同一共享窗口内，不能据此永久禁写 /stop。

同代次/config 的 status-only successor 若继承在途业务 proposal，会携带该 proposal 的本地 lineage 身份。前驱写入 GET 验证成功后，只将精确继承该 proposal 且仍有效的 successor expected baseline 推进至已验证全名；独立业务 proposal（即使文本相同）不推进。后续真实人工名不匹配仍拒绝，不宽泛放过 expected-name 检查。

diagnostics 有 rename_deferred、rename_coalesced、rename_backoff、rename_budget_exhausted、rename_circuit_open、rename_probe、rename_circuit_closed、rename_lineage_advanced；Runtime.report()/status.json 的 renames 给出 pending_count，以及每线程有限 due（monotonic seconds）、failures、blocked、pending generation/current_generation/status/kind 和 scheduled。blocked 仅表示当前 cooldown 尚未到期，不再是 due=null 的永久锁死。报告不暴露业务标题或事件正文。drain() 只等即时工作及正在执行的 deferred GET/写入，不等 sleepers；aclose()/unload 使写入失效并取消 deferred sleep/GET，绝不在关闭后补发。Consumer 可注入 clock/sleep；测试用手动时钟推进，不实际等 600 秒。gateway smoke 只在隔离的插件副本注入时钟，先验证 stop 的 pending 代次/状态、有限 due、未 blocked 且有 scheduled task，再推进预算，断言精确 [已暂停] Synthetic Business [42] PATCH 和后续 GET readback 完成后才发送 /new。

边界：预算、熔断、退避和 pending 仅在当前 consumer 内存中，不跨重启恢复。其它客户端/人类的改名不可见于本地 dispatch 历史，Discord 仍可能 429；超时也可能发生在远端已执行之后，下次先 GET，不能宣称取消请求等于远端撤销。保守预算是本地 dispatch 计账，不保证远端执行时刻或所有客户端的共享额度。这一机制不保证 Discord 跨客户端原子性，不修改 Jev/fork 决策、阈值/问题、SessionDB provenance 或归档行为，也不代表已在生产 Discord 验证。

## 原生身份与模型所有权

原生 pre_llm_call 读取任务实际绑定的 ContextVars，精确匹配 callback session_id/非空 turn_id、profile home、scope、thread/chat、session_key 与已 GET 验证的 admission message_id。禁止 get_session_env 的 process-env fallback。gateway/run.py::_set_session_env 与 run_turn.py 的真实绑定、plugins_dispatch.py::_run_hook_callback_bounded 的 copy_context、plugin_stream_hooks.py::_worker 的逐 envelope context.run 均已通过真实生产者/dispatcher 测试。

冷 admission 身份 GET 与 prologue 并发时只保留一个最新精确绑定，不靠近时/正文关联。SDK 和 admission 的同一个 message_id 共用活动代次；SDK 单独看到输入仍不能授权新工作。human 先立即 direct，再在同一 prologue 绑定语义证据。工具完成、完整 interim 和最终文本现在都能进入统一判断；post_llm_call 是可见输出证据，绝不是最终发送成功回执。

NativeTitles 以真实 Hermes session_id 用 SessionDB 公共 API 读写并验证行，不做 SQL 或 user provenance 降级。Discord 是已接通的 projection；CLI/TUI 和其它平台自动身份 hook 尚未接通，通用 helper 不是通用自动标题功能的证明。SessionDB 标题和 Discord 当前业务名各自读取；rename 问题以实际 Discord base 为当前投影依据，避免原生行无法重复更新时反复判断过期业务名。

初始业务投影权只可从匹配当前 Discord base 的可信 native snapshot 建立，或由已授权业务写入的独立 GET 确认推进。prefix-only PATCH/无变化返回只保留当前业务名及前缀所有权，不创建业务 provenance；native snapshot 不匹配时保持未拥有。已有指纹不自动收编人工分歧，Store reopen 保持此边界。第一次前缀写入不是过去人工改名已获授权的证据。

生成/歧义 target 保留产生事件的精确 task/profile/AGENT_REF context，运行前复核 live parent。task=None + provider/model override 仅绑定标签，不能消除 named-provider resolver 的 TOCTOU；因此 NativeTitles 仍不向 ctx.llm 传任何请求。新的 build_cache_parity_fork 从父 _current_main_runtime 继承宿主已绑定 endpoint/transport/credential_pool，插件不查看 api_key。task_cfg={} 禁止配置改路由，routed=True 或构造后 route 不同则在 run_conversation 前拒绝。客户端门槛还在构造后及真正 request-local client 出口以内存等值检查 SDK 有效 headers/query/URL；mutable extra_headers 不能仅凭 route 字符串相同获得授权。静态 OpenAI Chat/Responses、Anthropic Messages API-key/bearer 有合成正向测试；动态 token provider、HTTP request hook/签名和未知 SDK 均 fail closed，不宣称所有认证方式已冻结。TLS/affinity 名称仍可能重读配置，具体边界见 CACHE-PARITY-FORK.md。旧的无 live parent fixture 仍零请求安全拒绝。

fork 只允许一轮模型输出，禁用普通/idle/micro/native compaction，并拒绝 facade/engine 的强制压缩及 iteration-budget summary。工具或无效输出不进入 agentic continuation；上下文溢出原样失败，无 auxiliary.compression 或一发摘要降级。同一轮仍可能有宿主 transport retry，不宣称一次 fork 等于一次 wire attempt。exact final promotion 绑定原证据 revision/config/generation，在 pending/Jev/标题生成期间保留，target tail 发布后唤醒复查；重复回执不追加语义/标题调用、不移动归档 due time，新证据或失效代次不能复用旧判断。

插件不新增或应用任何 provider/model/config 权限：fork 只使用当前已验证父 agent，插件的 llm override 设置不参与此路径。宿主 instant derived 命名保留；生产启用前仍须确认独立后台 model-upgrade writer 的交接，避免两个 LLM writer。插件不修改宿主 auto-title 回调或 adapter。歧义 status-only 判断不取得标题写入权。

## 关键未完成项，不是完整验收声明

冻结宿主 automatic provenance 只允许 untitled/derived→llm 一次；llm→llm、user/legacy-user 受保护。插件从不调用用户 setter 或降级来源。该限制只阻塞原生行的重复更新：如果快照未变，Discord 仍可按单独的当前名/作用域/代次保护更新，native_title_write_blocked + title_projection_partial 明确部分成功。并发人工改名仍取消旧候选。单独 GET 验证 Discord，不声称两端 synced。

满足完整需求所需最小新增宿主 API（提议，不是现有函数）：

    compare_and_set_automatic_title(
        session_id, expected_title, expected_source, desired_title,
        owner, expected_revision
    ) -> applied/current_title/current_source/revision

该事务需允许同 owner 的自动 llm 标题更新、拒绝 user/更新的 revision、保留 uniqueness 与隐藏 Bot Chat 保护，绑定精确当前 session 行（压缩旋转需公开新的 identity/revision）。这样无需插件自建通用 ledger 或改 SQL，即可实现后续真实话题变化，并原子保护同时发生的人工 /title。

其它缺口见 REQUIRED-HOST-SEAMS.md：native final send、参数限定/pending/background-only command effect 和即时 busy admission。pre-context normalization 已通过既有 pre_gateway_dispatch 实现默认关闭的 normalize_context，范围与消费者影响见 CONTEXT-NORMALIZATION.md。canonical running /stop 的 [已暂停] 已实现，不再被原参数缺失阻塞。原生自动归档、CLI/TUI 自动命名和全量忙时状态仍不宣称完成。

## 证据界限

计数 fake peers：配置关闭/不改名/正向、human/tool/final burst、重复 final/ack、延迟 judgment/生成时 30 次新事件只一次最新 follow-up、后续 stage、stop/reset/config/manual 失效、invalid generation、独立 rename-only/direct-only、部分写入与重试上限。

真实宿主：PluginManager 发现/注册；真实 pre/tool/final/stream producer；gateway 自身 ContextVar 绑定；并发无关 session、内部复用 admission、child、空身份、env-only、错误 scope/profile、busy/reset 拒绝；真实 SessionDB compression tip rebind/旧行拒绝。新增 real AIAgent + real fork builder + socket-free HTTP transport 覆盖 prefix/route/cache scope、工具拒绝、usage/持久化隔离、取消与非阻塞。旧 PluginLlm fixture 无 live parent 时仍零请求。四个真实 gateway 进程 smoke 还实际执行 scripted terminal printf，并检查 native_turn_bound/native_tool_message/native_assistant_message，没有在真实 Discord/Jev 上推理，也没有接生产 bot。

另有 gateway reuse 模式：两条连续正常消息使用同一个真实 agent，第二次工具/最终 direct 状态均实际选中。test_reused_native_agent.py 则运行同一个真实 AIAgent 两轮，经原生 turn facade 自行绑定、真实工具执行与 hook worker，第二轮 tool/final 各实际调用一次合成 Jev HTTP fixture；没有测试侧 bind_subagent_parent 来掩盖复用空 raw ID。它与 gateway cache reuse 测试互补，不冒称真实模型评估。
