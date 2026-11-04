# 最小可选宿主接缝（提议，未实现）

基准宿主 bf4cf32dc47f72e937ad8f925a365520c8ef5e74。此插件没有修改/猴补宿主。第一、二项 API 名只是提议；第三项现已利用既有 hook 实现 opt-in 子集；第四项说明现有内部 fork 机制及未来公开化需求。不能把测试替身称为已安装的补丁。

## 1. 可重复且保留来源的自动会话改名

位置：hermes_state_titles.py::_set_session_title / SessionTitlesMixin.set_auto_title。
最小效果：增加事务式 automatic-title CAS，传入确切 session_id、expected_title/source/revision、owner、desired_title；允许同 owner 的 llm→llm 更新，拒绝 user/legacy-user、隐藏/结束会话及并发改名，保留现有唯一性检查。返回 applied 与实际 title/source/revision；压缩后必须重新定位当前物理行。
测试：derived→llm 后相同 owner 再改一次成功；并发 /title 胜出；错误 owner/revision、旧压缩行均不写。
受影响行为：通用 SessionDB 行可持续随话题更新。目前一次自动升级可用，但 llm→llm 不可用。Discord 标题是另一投影：插件已可独立更新，原生行受保护时明确报告 partial，不宣称双端同步。
性质：完整通用重复改名的阻塞，不是 Discord 状态/业务标题的阻塞。CLI/TUI 自动身份接线本插件尚未实现，单有这个 CAS 不会自动补齐它。

## 2. 确认最终投递结果

位置：gateway/platforms/base.py::_process_message 的最终 stream/nonstream 发送完成处；不是 finally 中的 _fire_post_delivery_callback。需在真实最终批次完成的权威分支发出纯观察事件。
最小效果：source/profile、session_key/session_id/turn_id、run generation、phase=final、实际 message_ids、delivered_at、full/partial/failed、suppressed/cancelled；覆盖最终流式 edit、拆分文字与必需媒体。不改运输、不让插件拦截发送。
测试：完整文字+媒体成功恰好一个 full；部分发送/失败/取消/无回复的 finally 不产生 full；旧代次成功不能归档新任务。
受影响行为：原生最终回复可开始前缀规定的归档延迟。当前 post_llm_call 只做状态证据，不能归档；已确认的 Publisher.delivered 单条消息路径可用。
性质：原生自动归档的真实阻塞。不是状态/标题更新的阻塞。已有原生 gateway/FIFO、process/delegate、clarify/approval 可提供本归属范围事实，无需另造“证明全世界空闲”的通用外部台账；这些只读连接器尚未安装，已知未观测的本任务外部工作仍须阻塞。不能仅增加投递事件就宣称原生自动归档已完成。

## 3. 构建会话上下文之前规范化标题元数据（已有 hook，已实现 opt-in）

位置：gateway/run_inbound.py::_hm_admit_event 在 auth/busy/command 之前 await pre_gateway_dispatch，然后重新读取 event.source。插件的 normalize_context 默认 false，使用 dataclasses.replace 仅改变 chat_name，同时保留 wire-invisible transport/identity/auth 和其它插件注解；旧 source 本身不改。此共同输入随后进入 _ephemeral_change_key、context renderer 和 agent signature 的 ephemeral prompt。

范围：精确 SDK cache path + thread name、静态/动态 scope 或合格 enroll_parents 首消息、未排除目标。不能识别 suffix、parent 缺失或空业务名时保留原事件。无 SQLite、REST 或后台任务，也不是准入/标题写入授权。真实宿主测试证明不同状态前缀的 key/render bytes 相等及同一 pin 对象复用、真实业务名变化仍刷新、默认关闭完全不变。

晚期 normalize_metadata 不变，仍独立默认关闭；所有显式 provider key 保留，不做 generated-key 修复。缓存 miss、Hermes semantic display alias、内部事件、已有 persisted pin、其它元数据变化及真实 cached/read tokens 仍有明确限制；不承诺完整缓存稳定性。无需新增宿主 API 即可实现本子集。消费者影响审计和证据见 CONTEXT-NORMALIZATION.md。

## 4. 普通模型同归属 dispatch（已改用锁定版本内部 fork）

冻结 agent/plugin_llm.py::PluginLlm.acomplete 只有 provider/model/profile 等标签，没有不可变会话 runtime handle 或原子 endpoint/transport/auth ownership 约束。agent/auxiliary_client.py::_resolve_named_custom_branch 在 dispatch 读取当前命名 provider 配置，故相同标签仍可发送到别的端点/账号。事前检查 + 普通 facade 调用不能封闭 TOCTOU。

所需效果（提议，不是现有 API）：由宿主签发与 plugin/profile/session/runtime revision 绑定的不透明 route handle；dispatch 在发送前验证并使用该确切 endpoint、transport、auth account，配置变化须拒绝而不是重新解析/切换。必须对重试也保持同归属，插件不能取得 raw key；禁用无关 fallback。测试需覆盖未变路由正向、同名 endpoint/auth/transport 变化、dispatch 中修改和零 HTTP 的拒绝。

上述公开 route handle 仍只是未来提议，不是当前阻塞项。NativeTitles 现使用宿主已存在的 agent.background_review.build_cache_parity_fork 和 side_question.trim_snapshot_for_fork：仅精确已验证的 weak-bound live parent，task_cfg={}，routed/route 漂移拒绝；无 one-shot/PluginLlm/provider fallback。宿主负责从父已绑定 runtime 传递凭据，插件不读 key。缺失父 agent 或内部 ABI 不兼容仍 fail closed，Jev/direct 不受影响。

这是内部耦合，不是公共插件 API。加载时验证 callables/signatures，升级还须重新验证语义。额外关注：宿主 executor 不传播 thread-local whitelist，fork 必须同时清空 valid_tool_names（保留 advertised tools[]）；客户端仍按已绑定 base_url 重读 TLS/extra_headers，affinity header 名称也依赖该 URL 的宿主配置。详见 CACHE-PARITY-FORK.md。没有为了消除残余而改宿主或自建凭据客户端。

## 其它窄缺口，不扩大上述四项

词汇 section 仅在新会话的冻结 platform 属于启用目标集合（当前仅 discord）时渲染，Discord 字节不变，4000 字符校验保留；空字符串由宿主静默跳过（hermes_cli/plugins_dispatch.py:571-580）。锁定宿主的 Discord gateway 使用 discord（gateway/config.py:222；gateway/run_turn_runner.py:1905、1126），cron 使用 cron（cron/scheduler.py:2496），内部 hygiene 使用 gateway_hygiene（gateway/run.py:74；gateway/run_turn.py:1277）；内部唤醒若沿用 Discord 会话仍按 discord 处理，不按进程推断。hooks 在 CLI 等非 gateway 进程仍会注册，但既有 platform/route 过滤保持 inert；本修复不改变 hook 注册，也不重写旧会话的 persisted prompt。

running-agent 的 stop_command / stop_command_handler 已足够确认 canonical /stop（busy handler 忽略参数）。pending/background-only/noop 与显式参数规则需要 gateway/slash_commands.py / run_busy.py 的 post-effect command observation，携带 canonical command、可选原参数、精确目标及成功类型。未知路由不会冻结所有线程。
忙时即时 steer/redirect/queue acceptance 仍缺统一观察；普通冷/复用 agent 的 pre/tool/final 路由已接通，不应因此要求一个新的全用途 admission/ledger 框架。

