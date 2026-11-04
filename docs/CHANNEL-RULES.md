# Per-parent channel rule sets

`examples/channel-rules.yaml` 是完整的非生产示例，覆盖 PR 跟踪、资讯、视频流水线、聊天桥接和创作入口五类父频道。ID 都是占位字符串。词汇配置不授予管理权限；原有 operations.enrollments / enroll_parents / exclude_threads 的登记和验证门槛不变。

## 格式、继承与限制

原有顶层 `auto_title`、`triggers`、`prefixes` 是默认规则。可选顶层 `channels` 是列表，每项包括：

- `parents`: 非空 Discord 父频道 ID 字符串列表。沿用 operations 的字面十进制 ID 校验：ASCII、非零开头、最多 20 字符；不转换数字或修正格式。
- `name`: 可选、非空、单行标签，最多 100 字符。仅供诊断与文档识别，不参与有效规则 revision，不影响路由或权限。
- `auto_title`、`triggers`、`prefixes`: 任意子集。存在的键整体替换顶层值，省略的键继承顶层值。没有 deep merge。

例如 `triggers: {assistant_message: true}` 会关闭此组的 user/tool 入口，即使顶层开启了它们；`triggers: {}` 关闭全部消息入口。`prefixes: []` 清空全部前缀及命令。省略 prefixes 则继承整个默认列表，而不是空列表。`auto_title: false` 只关闭业务名判断/生成，不关闭状态前缀更新。完全不管理的组需要 auto_title=false、关闭事件入口，并且前缀没有 command_list。

最多 64 组、总共最多 200 个 parent ID；同组重复及跨组重复均拒绝。每项沿用现有严格校验：未知字段拒绝，YAML 重复键（包括嵌套键）拒绝，每套最多 200 个前缀、每项最多 100 条完整字面命令、display/description 长度及布尔/延迟限制不变。channels 不能嵌套。父 ID 以及组的 name 不参与有效规则哈希；前缀顺序仍有意义（direct/command 首个匹配）。

## 路由、revision 与 reload

静态 Enrollment.parent 或可信 GET 后动态登记的 parent 选择有效规则，没有命中就使用默认。Telegram 没有 Discord parents，始终使用默认规则，不接收 Discord addendum 或其它组的标签集合。

每组在 parse 时成为完整、不可变 Config。revision 使用与 v0.2.1 相同的规范化 JSON + SHA-256，只哈希该组有效的 auto_title/triggers/prefixes。默认 revision 不包含 channels。只修改 A 组不会改变 B 或默认 revision；修改顶层只影响实际继承了变更值的组；移动 parent 映射只在有效规则改变时使该线程失效。

真实 Consumer 的事件去重、GET 已验证发布器收据、direct/command 路由、pending/tail/Jev、标题判断与同归属 fork 候选、立即/延后 rename 的 revision/generation 检查均绑定该线程的有效 Config。确认 /stop 的 canonical_command 同样使用该组；组内没有 /stop 时中断仍撤销旧工作，但不附加默认的 [已暂停]。尚未知 parent 的命令只用所有组做预筛，取得可信来源并登记后才按目标组选择状态，不借其它组的命令授权写入。

loop 内 `Consumer.configure(config)` 比较每个线程有效 revision，只撤销变化线程的 pending、在途旧结果和关闭授权，并清除其旧 current_status。持久关闭候选记录有效 revision，consider / tick / recovery 亦按目标线程复核；不确定远端归档写入仍保留恢复日志，不能用配置变更丢掉日志。未变化线程保留 pending、代次和关闭候选。`Runtime.reconfigure(config)` 是同 loop 的库入口，会先检查 prompt 预算，同步 runtime/consumer，并仅把默认规则传给 Telegram。没有文件 watcher 或远程重载命令；正常部署仍由操作者重新加载插件。

`report()` 和 status.json 的 `rule_sets` 为默认组 + 按首个 parent ID 排序的各组摘要：name、parent_count、12 字符 revision 前缀（字段 revision）、prefix_count。默认组 parent_count=0 表示 fallback，不尝试枚举未映射频道。摘要不含标题、消息正文或 parent ID 列表。既有 config_revision 仍指默认组，不能代替全部组摘要判断编辑是否发生。

## 全局识别与逐线程删除权限

识别（recognition）与删除权限（removal authority）分开。所有有效组（包括默认）的 displays 联集，加上所有 owned / thread_owned / legacy_owned 识别历史，用于识别开头最长 token；这不授予删除其它线程现有标签的权限。生成业务标题在 channels 存在或省略两种模式都拒绝任意位置字面包含全局已识别标签的提案（开头、正文、结尾均拒绝），独立于删除权限，并保留原 identifier_lost 检查。这是无 channels 的 v0.2.1 等价性唯一刻意例外：只多拒绝模型输出，不改变 prompt bytes、revision、Jev payload 或原字面删除序列。全局识别也用于禁止重新附加其它组的状态。

有 channels 时，线程 T 仅能剥离其有效规则集的 display，或插件曾在 T 上实际 PATCH 并 GET 回读验证成功的标签。每一步先找全局最长开头 token，再检查权限；遇到未授权 token 就停止，不能回落删除较短的已授权子串。删除一个授权标签后重新执行此判断，支持堆叠标签。例如默认只授权 `[X]`、`[run]`，其它组独有 `[X]foreign` 时，`[X]foreign Business [42]` → `[run] [X]foreign Business [42]`，`[X] Business [42]` → `[run] Business [42]`，`[X] [X]foreign Business [42]` → `[run] [X]foreign Business [42]`。

同组 `[长期跟踪] Foo` 切换到 `[执行中]` 得到 `[执行中] Foo`；T 从 A 移到 B 后，只要 T 自己的已验证所有权证据仍保留，就能替换 A 的旧标签而不叠加。此保证受每线程 16 标签、1024 线程 FIFO 上限约束：证据淘汰后，移动线程可能出现 `[B] [X] Business [42]` 这样的旧标签叠加，但不会因此删除外来标签。从未写过该标签的线程 U 不借用 T 的历史。另一个 parent 声明 `[长期跟踪]` 不允许默认组删除它：`[长期跟踪] 护花使者`、`[长期跟踪] 囡囡乱拉` 都保留此标签为业务文字，默认 direct 更新可能得到 `[执行中] [长期跟踪] 囡囡乱拉`。如需避免叠加，仍须 exclude_threads 或给其 parent 设置自己的规则集，不能靠其它组收编。

SQLite 新表 thread_owned(thread,prefix) 与原全局 owned 在同一个已验证 rename 点、同一事务中写入。相等的 GET/no-op、失败或未验证 PATCH 都不新增所有权。每线程最多 16 个标签，最多 1024 个线程：按首次验证插入的 rowid 顺序淘汰最旧标签；线程按最旧仍存证据 rowid 淘汰，重复写入不刷新年龄，无时钟平局。淘汰只缩小删除权限，不从全局 owned 反推回来。启动从 SQLite 加载不可变内存 map，runtime 在启动及 loop 报告更新时发布快照；pre_gateway_dispatch / middleware 仅访问内存，不读 SQLite。

旧版只有全局 owned，不能证明具体线程归属。迁移时一次性复制到 legacy_owned，并持久保存这个边界（后续重启不把新全局行当成旧数据）。有 channels 时，仅 fallback 默认规则线程保留这些旧标签的删除兼容权限；显式映射到一个继承默认值的组也不获得这项例外。默认 displays 本身始终有权限。非默认组只用自己的 displays 和逐线程证据。这是明确、保守的默认组迁移选择；不会向所有 parent 扩散旧全局权限。

没有 channels 时，删除仍严格等于 config displays + 全局 owned，包含早期 context normalization 和 normalize_metadata，保持 v0.2.1 原字面删除序列；只有上文生成校验的全局任意位置标签拒绝被刻意加强。显式 `channels: []` 仍启用逐线程删除（所有 parent fallback 默认），不等同于省略键；此模式标记不改变有效规则 revision 或 prompt bytes。Telegram 接收默认规则时同时清除此 Discord 模式标记。engine render/strip、tail 基线及生成长度检查的删除部分、延后 rename 的新鲜 GET 重渲染、两类 normalization 都使用同一 removal_prefixes 权限策略及 strip_authorized 最长识别门槛；retained_display 仅按全局最长识别检查有效组的可重附状态。关闭流程不解析/删除标题，只校验线程有效规则中的关闭候选。

业务标题所有权另有原有可信 snapshot / business fingerprint 门槛，标签识别或删除权限不授予业务改名权。PR 跟踪组设置 auto_title=false，示意外部机器人按前缀复用名字的场景；视频流水线组设置 false，示意外部发布脚本拥有名字的场景。插件不连接或修改这些外部写入者。

## 冻结 system prompt 与缓存

宿主 frozen_info 只有 session_id/model/provider/platform/profile_name/cwd，没有 thread 或 parent。不能在这个接口中按线程注册 section，也不能每条消息改 section。

Discord 始终只注册 `discord-thread-status.vocabulary` 这一节。无 channels 时，默认 prompt 完全不变：通过固定宿主真实 render/format/freeze 路径的 framed UTF-8 为 3743 bytes，SHA-256 为 `15354285005bb00e0e9bc229fb19627acf011a0b29b08a03d0a7a9f527568997`（examples/discord.yaml）。Jev payload、默认 Config 规范化哈希也保持兼容。

有组时在默认 prompt 后追加固定 addendum：按排序后第一个 parent ID 排组，每组 parent ID 同样按字面排序；列出 name、parents、有效 revision 和该组所有有效 display:description 行（含继承项）。revision 使仅触发开关/auto_title/命令等有效策略修改也反映到下一次冻结提示。它不是权限或工具授权。注册时一次性生成；不同 session/message 不改变内容，两次 register 产生同样 bytes。默认 + addendum 共用原有 4000 字符预算，超出则 register 明确拒绝，不静默截断、不只丢掉后几组。较大词汇需要操作者缩短描述或简化组，不能靠绕过预算。

修改 channels 的提示内容会在重新注册并建立新 session 时改变一次冻结 prompt，可能造成一次缓存 miss，不是逐条消息 miss。组名/parent/描述编辑即使不改变有效规则 revision，也可能改变固定 addendum。已有 session 的冻结 bytes 不会被 reconfigure 偷改，需要新会话；没有真实缓存命中率保证。

这个固定 section 必须描述所有组，无法按线程隐藏其它组词汇，这是宿主无 parent 信息的明确边界。实际 Jev 问题、fork 有限候选、命令和写入门禁仍按线程选择；不会以 prompt 中出现其它组标签当成可执行策略。Telegram 目标只得到原默认 prompt，Discord channels 编辑不改变它。
