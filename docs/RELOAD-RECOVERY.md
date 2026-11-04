# Plugin-only Discord reload recovery

这是插件自身的窄兼容层，不是 Hermes 通用热重载修复。

## 原因与接续路径

Hermes force discover_and_load 先 unload。BasePlatformAdapter 按 (plugin_name, factory.__qualname__) 在同一个 native client 上去重；新 Runtime 的同名工厂可能永远不会再被调用。纯同名 sweep 的 _notify_plugin_loaded 没有新增名字，不能依赖 rewire 事件。

插件保留原 register_platform_handler 冷启动入口。在注册末尾及后续 Discord post_gateway_admission hook 中，额外只读查找已经存在的现役 runner；绝不为了找 runner 导入 gateway.run。支持模块形式和 python -m gateway.run 的 __main__ 形式，且只认可同一宿主源文件；多个不同 live runner 拒绝。

只有确认以下条件才向 native.loop 投递一个插件自有恢复任务：

- Runtime 固定 home 同时等于 runner 模块启动 home 与宿主 routing process home。
- runner._primary_profile_name 明确为 default，不猜 missing profile，也不借 named/shared-bot fallback。
- _authorization_adapter(DISCORD, 'default') 是 runner.adapters 中同一对象，adapter.gateway_runner 指回该 runner，owner profile 为原生默认表示，platform 为 Discord。
- client 是现有 discord.Client、ready 且未关闭；native.loop 正在运行且恰为 runner._gateway_loop。
- 所用内部源文件与冻结 source ABI 指纹一致，授权方法仍使用该宿主 mixin 定义。

任务开始时重新验证上述身份，然后复用 Runtime.factory / _boot。没有随机工厂名、宿主方法猴补、wired-set 写入、第二个 bot、端口、服务、cron 或跨 reload broker。每个 Runtime 最多一个排队 handle 和一个恢复 task；原工厂仍负责同 native 幂等。unload 立即关闭运行授权，后续 owning-loop cleanup 取消 handle/task/boot、移除监听器、关闭消费者和 DB。排队实例被连续 reload 或 disable 淘汰后不能复活。

## 锁与截止

Store 原有非阻塞 exclusive flock 不变。只在实际 Store 构造抛出精确 state_writer_conflict 时，以 50 ms 间隔、最多约 3 秒重试；不探测后重新获取、不删锁、不重试其它启动错误。旧 Runtime 的异步清理可以在此期间释放真实 lease。

恢复排队有效期 10 秒，任务中的 boot await 另有 10 秒截止。超时、取消和其它启动异常会关闭已获得的 Store、SessionDB、Jev client/consumer，并移除已安装的 Discord listeners；失败不自动无穷重启。冷启动同样使用有界 writer 交接，但没有给既有全部冷启动工作新增统一截止。

协作式 asyncio 截止不能抢占被宿主阻塞的 loop。已发送到 Discord 的 HTTP 写入不能被“撤回到发送之前”；旧代码现有的代次、GET 及 cancellation fence 不变。测试覆盖了停在发送前 await 的恢复消费者卸载后没有写入。

## 版本范围与诊断

宿主验收入口 scripts/test_current_host.py 与完整测试入口 scripts/test.py 都精确校验 HEAD bf4cf32dc47f72e937ad8f925a365520c8ef5e74（v0.22.2 线）。产品只读锁定 gateway/run.py、gateway/authz_mixin.py、gateway/platforms/base.py 和 hermes_constants.py 的 SHA-256（见 thread_status/recovery.py），不执行 git、不改宿主。在 v0.22.7 上这四份源码已变化，因此恢复路径会安全 no-op，冷启动注册照常。其它 source ABI 不匹配时恢复是安全 no-op，原冷启动注册不受阻；升级后必须重新核查，而不是自动接受新版本。

诊断使用固定 reload_recovery_ 前缀。各理由每 Runtime 至多计一次，写入现有 integration logger；只有拿到 Store 后才有 status.json，不能把旧快照当在线证明。

- queued / started：已排队 / boot 完成并保存快照。
- writer_wait / writer_timeout：等待旧 lease / 等待耗尽；startup_failed 同时保留原启动失败统计。
- queue_timeout / startup_timeout / cancelled / failed：有界失败；不要无限 reload 规避。
- host_unavailable / host_incompatible / runner_seam_missing / runner_incompatible：缺失、不兼容或无法读取内部接缝。
- runner_missing / runner_ambiguous：没有或不唯一的现役 runner。
- owner_home_mismatch / owner_profile_unsupported / adapter_owner_mismatch / adapter_missing：归属无法证明；绝不回落其它机器人。
- native_missing / native_disconnected / loop_unavailable / target_changed：native 不可用、断开、loop 不匹配或排队后目标变化。

没有 live adapter 的冷启动由原工厂处理。注册时 disconnected/runner 缺失且原工厂又被去重跳过的情况，可在后续可信 admission 重新尝试；启动前的那条 admission 不缓存、不重放，因此可能只恢复接线，要下一条普通 admission 才产生状态。启动已失败或目标在 task 内变化后，需要下一次明确 reload/restart；不在后台轮询。只支持默认 launch profile 的 Discord 恢复，不扩展 Telegram/named profile，不保证运行中重建为另一个 client 的迁移。
