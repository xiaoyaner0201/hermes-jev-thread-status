# 实现覆盖、冻结宿主证据与未证明部分

宿主基准：bf4cf32dc47f72e937ad8f925a365520c8ef5e74（v0.22.2）。只读、不 fetch、不更新、不猴补宿主。测试通过明确的 HERMES_SOURCE 导入该 checkout。下列文件/函数引用均指这一 HEAD，不代表未来版本。

PluginLlm 标签路径仍零 dispatch；NativeTitles 改用真实 live parent 的宿主内部 cache-parity fork，保留前缀且只追加一条 user message。新增真实 AIAgent/build_cache_parity_fork + fake HTTP transport 测试证明绑定端点/账号、prefix/cache scope 一致、工具拒绝、usage 隔离、硬截止和旧 revision 禁写。不是公共 API，也不证明真实 provider cache-read。契约和升级残余风险见 CACHE-PARITY-FORK.md。

## 已执行的测试层次

1. 纯库：严格配置、first-match/direct/command、全候选 + NO_CHANGE、字面前缀、Unicode 标题、HTTP 协议/失败/连接复用、代次与配置失效、合并及末尾 final、关闭门槛/分页/重启/竞争/GET 验证/重试上限/单写入者。
2. 原生注册与 producer：真实 PluginManager 从临时 HERMES_HOME 发现 plugin.yaml，执行 register(ctx)。真实 run_post_admission_hook、model_tools._emit_post_tool_call_hook、turn_finalizer._apply_output_hooks 与 middleware dispatcher。不是 fake ctx。
3. 真实请求构造：原有晚期 middleware 测试保留，证明单独 normalize_metadata 不能修复较早的 pin/key。新增 normalize_context 测试使用真实 SDK 缓存、DiscordThreadTitlesMixin formatter、SessionSource/MessageEvent、build_session_context_prompt、GatewayRunner._ephemeral_change_key / pin，证明两个状态前缀得到相同 key、渲染 bytes 和同一 pin 对象；默认关闭完全不改事件。真实 PluginManager 注册及 _hm_admit_event 验证 auth 前替换与其它 policy hook 的两种顺序；不是缓存命中成功声明。
4. 原生网关进程：python -m gateway.run、真实 DiscordAdapter、真实 discord.py SDK，连接 loopback synthetic Discord HTTP/WebSocket peer 与 synthetic provider。验证被拒用户不进入模型、获准冷消息实际标题 PATCH/GET、实际可见回复、流式活动期间真实 /stop effect hook、/new 的 session reset producer、父频道不改、无 archive PATCH、SIGTERM teardown 和进程组清理。
5. 构建：pip --no-index --no-deps --no-build-isolation 生成 wheel；只安装到 .artifacts/wheel-install，从其它 cwd 导入实际安装包并解析原生 entry point。没有全局安装。
6. 真实 task ContextVar prologue/tool/visible stage/final 生产者及 worker 传播；SessionDB 确切 session 行自动升级和 provenance 保护、独立 Discord projection GET；native gateway 实际 printf 工具执行。新 fork 测试拦截同步 httpx transport，绝无 socket。旧无 live parent 的 PluginLlm 生成 fixture 继续零 dispatch。Jev 的计数/分类 fixture 是 synthetic，不把它当生产准确率或投递证明。

测试入口 scripts/test.py 构造干净子进程环境（不复制继承凭据）、独立 HOME/HERMES_HOME/TMPDIR，固定选定解释器，并设置 HERMES_DISABLE_LAZY_INSTALLS=1、PYTHONDONTWRITEBYTECODE=1。测试进程和网关子进程都禁止非 loopback 网络。宿主 run_tests.sh 会预编译宿主文件，故不适用于本任务的只读限制；未向宿主复制测试或临时补丁。

证据日志在 .artifacts/，最新完整执行日志以交付说明为准。单个 pytest 总截止 570 秒，工具调用前台执行；原生网关的等待、退出与 peer 均有独立截止。没有遗留常驻测试服务器。

## 实际原生连接表

- pre_gateway_dispatch：normalize_context 默认 false。async callback 被 ainvoke_hook 在 gateway caller loop await；仅 SDK cache + 内存 scope，无 SQLite/REST/后台任务，返回 None。替换 event.source 而不改原 source，保留路由/鉴权/transport 注解，auth 随后重新读取。完整消费者影响见 CONTEXT-NORMALIZATION.md。
- post_gateway_admission：gateway/run_inbound.py 的 _handle_message 在鉴权、内部消息、busy/command 分流之后调用 gateway/run_inbound_consumer.py::run_post_admission_hook。消费 source 快照和 message_id；插件再 GET 精确 Discord 消息确认作者非 bot。未知身份、父频道、未登记目标不写标题。callback 返回 None，真实用户请求继续进入宿主。
- SDK on_message / on_message_edit / on_interaction：只用于关闭安全取消/旧代次失效。不把“SDK 看见了”当成“已获准接下请求”。机器人回执、插件自身改标题不会因此启动 Jev。
- pre_llm_call：自动从真实 task-bound ContextVars 校验 source、profile home、scope、session_id、非空 turn_id、session_key、已 GET 验证的 admission message_id；拒绝 process-env fallback。其 callback 与 stream hook 的 worker 都由宿主 copy_context 传播。精确接线和 native count tests 见 SESSION-TITLES.md；不再用手工 bind_turn 伪装产品覆盖。
- post_tool_call：实际 producer 位于 model_tools.py::_emit_post_tool_call_hook；匹配上述原生绑定与代次后消费完整完成结果。压缩旋转需真实 SessionDB compression tip；旧行不再消费。
- post_llm_call：agent/turn_finalizer.py::_apply_output_hooks 确定完整可见最终文本后进入状态/命名判断，不再把普通状态更新卡在最终投递门槛。它早于 gateway send，仍记录 assistant_delivery_unproven，绝不当 verified receipt。
- on_interim_message：agent/stream_delivery.py 的完整 visible segment producer，经 plugin_stream_hooks 的真实 context worker 分发；只消费完整可见 stage。token delta、reasoning、编辑增量不分类，没有凭此启动归档。
- agent_loop_stopped：gateway/run_agent_cache.py::_interrupt_and_clear_session 在真实 agent 上发出。stop_command/stop_command_handler 可匹配 canonical bare /stop 并立即暂停；不从命令 attempt 推断成功。显式参数规则未知、pending/background-only 仍单列诊断。
- pre_command：只取消旧候选，返回 None，不据此声称命令成功，也不拦截/延迟命令。
- on_session_reset：以 old/new session_id 的已知精确映射清除目标旧绑定；未知映射仅诊断，不取消无关已登记线程。
- llm_request：agent/turn_api_request.py::build_api_request 在 transport build_kwargs 和 Codex preflight 后调用 public middleware。只改 Current Session Context 的真实元数据位置；用户输入、工具结果和历史不改。
- native factory：DiscordAdapter.connect 调用 BasePlatformAdapter._wire_plugin_handlers(native)，获得 commands.Bot 与只读 adapter。插件只 add_listener，不替换 SDK 核心 listener、不改 adapter 方法。
- ctx.on_unload：同步关闭 consumer 写权限并中断 fork，再投递到所属 loop 异步清理。同步 fork/取消使用专用 daemon 线程，join 有界；非协作 worker 未退出仍占 session slot，不能偷偷启动第二个 fork。测试核对合作式中断实际退出、无 asyncio worker/admission/listener 残留，以及非协作路径最终释放后的真实退出。

## 公共接口缺口：为何没有假装完整覆盖

### A. 忙时准入；冷路径工具/助手路由已接通

run_inbound.py::_hm_handle_running_session_message 的 redirect/steer/queue 早返回和 base adapter 的 pending queue 都没有 post_gateway_admission（run_busy.py 提供队列/redirect 辅助方法）。其 SDK 原始消息可以取消计时，但未证明宿主接受了新工作。队列也不能被擅自称为“开始执行”。原生 smoke 分别以 interrupt、steer、queue 模式验证忙时 follow-up 不被插件冒认为冷准入。

缺 callback kwargs 字段不等于缺路由。gateway/session_context.py 的真实任务 ContextVars 经 gateway/run.py::_set_session_env、worker copy_context 传递，可可靠绑定冷 admission 与 pre/tool/完整助手回调。新增测试实测并发无关 session、内部复用、child、env fallback、错误 profile/scope、reset、busy 失效、真实压缩 ancestry，见 SESSION-TITLES.md。忙时新消息没有统一 admission receipt，不能仅在 pre hook 看见用户正文就重新授权；忙时 SDK 使旧工作失效以后，不复用老 admission 恢复写权限。

剩余需要的 API：所有实际 busy/steer/redirect/queue 准入入口统一发出 source + message_id + session/turn/execution_generation + internal/command provenance 的 receipt。冷路径已使用现有上下文接通，不把该缺口泛化为所有自动工具/助手状态均不可做。

### B. 可见阶段和最终投递

agent 的 post_llm_call 和 interim hook 不提供 Discord 最终消息 ID、发送/编辑的成功结果及阶段归属。SDK 的 bot message create/update 也没有可信 turn/phase，可能来自工具、内部公告、其它 bot、拆分输出或流式重写。插件没有靠正文相同就将其升级为 final。

需要的 API：gateway 投递结束的 source-aware receipt，含 phase、精确 message_ids、成功、实际时间和原 execution_generation。Publisher.delivered 是已经实现的受信任调用接口，GET 独立核对单条消息；Hermes 主回复与外部发布器的调用方尚未接上。

### C. 精确 `/stop` 形式与 pending 分支

agent_loop_stopped 只有 session_key/platform/reason/invalidation_reason，没有 raw command、args 或触发 message_id。忙时 /stop 故意绕过 pre_command。不能仅从 stop_command 得知是字面 `/stop`、带参数、还是别名。pending sentinel 分支根本不发 agent_loop_stopped（run_agent_cache.py::_interrupt_and_clear_session 明确守门）。

busy handler 实际忽略参数，成功 effect 确认 canonical /stop，足以匹配配置的 bare /stop；不需要重建被忽略的原拼写。首匹配顺序保留：更早的 /stop special 不能从 canonical-only effect 判定，记录 argument_match_unknown 且不落到后面的 bare 规则。paused 仍是 command-only，/new 和 attempt/noop 不选暂停。

需要的 API：成功命令效果 receipt 附认证 actor、完整原命令/参数、message_id 和代次；pending/no-op/失败必须区分。

### D. 主模型标题与缓存键

adapter_thread_titles.py::_format_thread_chat_name 实际输出可能是 guild / #parent / thread。中间件使用 SDK 提供的 guild/parent 前段定位，标题中 `/`、业务括号和真正人工改名都保留。Current Session Context 的 Source 与 origin 是本次归一化位置；Channel Topic、其它规则和全部 user/history 均不处理。名称被宿主截断或结构不明时不猜。

仅使用晚期 normalize_metadata 时，run_agent_cache.py::_ephemeral_change_key 在归一化之前已经包含 chat_name。新增 opt-in normalize_context 在该 key 之前替换 source，使精确识别的 scoped status-only 改名不再重新 pin。agent/transports/codex.py::ResponsesApiTransport.build_kwargs 仍在 llm_request 之前根据 instructions、tools、逻辑 cache_scope_id 生成 prompt_cache_key，随后 request_overrides 可以覆盖它。Chat transport 亦在出站 middleware 之前生成。

middleware kwargs 未直接提供全部 scope/key-origin；确切 caller-bound agent 和原生 scope resolver 可支持受限 generated-key 修复，但未实现该模式。显式相等 key 也必须保留；插件没有重写 provider keys。normalize_context 让较早的共同输入稳定，而不是在出站补造 key。SDK miss/display alias、首次启用和其它元数据变化不保证稳定，真实 cached/read tokens 未测。见 CONTEXT-NORMALIZATION.md 和 REQUIRED-HOST-SEAMS.md。

### E. 后台工作、归档写入者与发布器

已有原生 scoped gateway/FIFO、process registry、delegate、clarify/approval 事实可供只读归属检查，不要求额外安装通用外部台账。这些连接器尚未安装，默认 facts_provider 仍为 None。原生最终投递结果不可观察是当前 auto-close 的首要阻塞；没有增加假想 feed，未来取得 receipt 也须接好本任务实际使用的生产者。

受信任 scoped facts 必须确认 task 身份与 fresh revision，active/unconsumed/unanswered 为零、非 keep_open。兼容字段 ledger_revision 只需本范围快照版本，不是全球台账。observed_through=None 可用于没有消息水位的范围事实；此时后续 bot 活动保守阻塞并恢复已归档线程。显式水位模式保留已有严格检查。未知本任务外部工作仍阻塞；不读取其它 profile/线程来证明全局空闲。

状态 DB 的 POSIX 文件锁只防止两个此插件实例共写，不防部署环境里其它归档脚本。exclusive_archive_writer 默认 false，归档关闭。若已有其它归档或改名写入者，须由操作者先完成交接。

## 明确未证明

- Jev 的真实准确率、成本、延迟和生产模型 alias 响应；测试响应全部清楚标注 synthetic，未冒称抓取自真实服务。
- 真实 Discord 的权限、限流、拆分消息、媒体投递、被删除/修改的 final，以及跨消息/PATCH 的所有分布式竞态。
- busy steer/redirect/queue 的全链路业务状态自动分类。当前仅有取消安全观察，不是准入覆盖。
- 原生冷/复用 agent 的 tool/完整 stage/final 已连接。新增 real gateway 两次连续正常消息复用同一实际 agent，第二次 tool/final 均实际选择状态；synthetic direct 分类不冒称真实 Jev 准确率。canonical stop 暂停已测；全 busy admission、完整缓存命中与原生自动归档未完成。
- 通用 SessionDB 持续 llm→llm 缺 provenance-safe CAS；Discord 业务投影已独立可用，原生行受保护时不阻止 Discord，明确 partial。CLI/TUI 自动 hook 未接线。最小宿主 API 见 REQUIRED-HOST-SEAMS.md。
- 与部署环境中既有发布器、归档或改名写入者的交接。

## 冻结宿主自身诊断

真实 smoke 留下的 Group Chat worker `tui_gateway/methods_onboarding.py` 的 Path NameError、relay initialize 参数不匹配、长 socket 路径 warning 均保留原样，没有修改宿主来“补绿”。Discord 原生链路仍可跑通。

网关本身在 SIGTERM teardown 完成后按 gateway/run.py 的现有策略退出 1。测试同时核对明确 teardown 日志与进程组不存在，退出码不当业务完成或归档证明。测试使用上游 chaos harness 同样使用的 python -m gateway.run，隔离 HOME、loopback peer，不使用 --force。
