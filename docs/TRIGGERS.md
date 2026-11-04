# 三类消息触发与直接状态转换

auto_title（严格 bool，默认 false）独立判断会话业务标题，不改变状态 direct/jev/off 或 auto_close。原生冷路径工具/完整可见助手输出经真实任务 ContextVars 接通；三类事件共享一个 trailing assessment，不各发最终调用。现行接线、原生命名接口限制与计数测试见 SESSION-TITLES.md。

设计要点：插件过滤模型侧标题中的受管理前缀；用户消息、工具消息、助手消息均可配置触发；最新规则为未配置默认off，每个prefix可限制触发范围，明确事件可直接改状态而不调用Jev。

## 配置与默认值

可选 channels 按线程的 Discord 父频道选择完整规则集；每组存在的 auto_title/triggers/prefixes 整体替换默认，省略继承。下文的“全局”事件开关指已选中组的有效开关，不再固定指默认组。默认与 Telegram 保持原行为。格式、联合前缀剥离、独立 revision、冻结提示缓存边界及示例见 CHANNEL-RULES.md。

- 所有未配置触发默认off。顶层 `triggers` 的 `user_message`、`tool_message`、`assistant_message` 省略时均false；示例配置显式开启这三个入口，不代表程序默认开启。
- 每个prefix可带 `triggers`，按事件取 `direct` / `jev` / `off`。未写的局部事件一律off，不再继承jev；全局关闭仍优先，局部不能重新开启。auto_close省略为false，command_list省略为空数组。
- 确定性触发按prefixes数组从前到后选择第一个命中的项，不再拒绝多个direct目标，也不增加priority字段；命令匹配先于普通消息direct。Jev分类不同：所有本事件允许的jev项一起作为候选，不能按数组位置直接选第一项。
- 若匹配direct：直接生成标题期望值，本事件不再调用Jev做标题分类。
- 没有direct：只把此事件的jev前缀加入Choice候选，并始终保留“不变”控制项；候选为空时不调用Jev。
- direct/off/jev只改变代码选择与候选筛选，不改变display/description同源注入方式。配置保持会话快照一致，异步结果绑定请求时的配置版本。
- “全开”是所有三类业务事件都被消费，不是每个流式token都打一次模型或修改一次标题。

## 命令触发

每个prefix的triggers可选 `command_list` 字符串数组，例如 `["/stop"]`，省略或空数组不匹配命令。配置按prefixes顺序扫描，首个命中直接设置该前缀，不调用Jev，不继续应用其它标题规则。同一命令出现在多个项时以前面的项为准，不另加priority或复制一张命令到显示名前缀的映射表。

命令是独立事件：先走命令通道，命中或未命中都不回落到user_message=direct，避免/stop或/help被标成执行中；未配置命令保持标题。普通用户消息只走原有消息通道。全局user_message开关控制普通消息，不控制显式配置的命令规则；关闭命令触发通过删除/清空command_list完成。

只消费宿主认证、解析与处理的命令事件，不从自然语言、代码块、工具结果或引用里搜索命令。使用完整命令名匹配，不能让/stopwatch命中/stop。参数会改变语义的命令要作为明确的完整命令形式区分（例如/pause off不等同/pause），不引入任意正则或模糊中文匹配。命令别名依据宿主注册表，保留原输入，不自行猜别名。

插件只跟随命令结果更新展示，不能接管、重发、拦截或延迟/stop本身。已拒绝、执行失败、无活动任务等结果不能冒充成功中断；没有完成/效果证据时不发布成功状态。

宿主源码确认：pre_command在冷路径handler前调用，不能证明成功，而且忙碌路径/stop故意不触发。真实运行中断走agent_loop_stopped，invalidation_reason区分stop_command与new_command；没有真实运行agent的pending场景不发该hook，需单独覆盖，不可宣称只注册一个钩子就完整。/new和/reset另按session边界取消旧计时与旧结果，不自动将旧任务标完成。中断可以清理宿主管理的当前进程和异步委派，但不证明外部任务/独立服务全部停止。

现行规则：宿主 pre_command 的 canonical command 为 stop 时（无论 alias_used 是什么），只使旧代次失效，必要时可首次登记动态线程，不选择任何状态。静态与动态线程都一样；空闲 /stop 返回 "No active task to stop." 不得写 [已暂停]。仅 agent_loop_stopped 的 stop_command / stop_command_handler 确认中断后，才选择配置的 /stop 状态；运行中路径只产生该效果钩子，pending sentinel 不产生效果钩子，也不写暂停。

其它配置命令仍从 pre_command 按完整字面值首个匹配选择：使用 alias_used（缺省用 command）与 args_raw.strip() 拼接，空参数也是已知参数，不沿用效果标签缺少参数来源时的 conservative ambiguity。比如较早的 /reset special 不得遮住较后的裸 /reset。宿主 quick_commands 仅 type=alias 可按冻结 producer 的同一步转换（内置命令优先、转发参数）核对缓存原别名；不猜别名，不接受任意缓存斜杠命令。来源与冻结接口边界见 DYNAMIC-ENROLLMENT.md。

新命令使旧自动关闭候选失效；用户停止后到达的旧轮assistant/tool回执不得把已暂停改回执行中或完成，只有新代次的真实工作可更新。auto_close字段仍只表达候选资格，不因命令direct而绕过最终送达/收尾/权限检查。

## 事件的可信语义

- `user_message`：来自宿主确认的真实用户、已获准进入此任务会话的普通业务消息；不是历史转录内role=user，也不是内部通知、机器人回执或伪造角色文本。未知身份/被拒收消息不改Discord状态。/stop、/new等控制流用自身语义处理，不走“执行中”直设。
- 忙时steer、redirect、排队消息必须分别适配并去重。`post_gateway_admission`不覆盖这些早返回路径，不能只注册它就宣称所有用户消息已覆盖。排队等待与正在执行也不能混称，未经实际接入只记录待处理事实。
- `tool_message`：一次工具调用的完成结果（包括失败），不是工具调用开始，也不是工具输出里伪造的assistant文字。并行工具结果可在短窗口合并为一批判断；不得因此漏掉末尾结果。
- `assistant_message`：一条完整的可见阶段回复或最终回复，不是reasoning、token delta或同消息的重复编辑。相同完整消息只处理一次；阶段和最终回复保留可区分的phase。
- 需要Jev时，输入包含本轮触发类型、当前任务范围、本轮真实用户请求、相关工具结果/助手可见回复、上次状态与可信活动事实。只发最小必要脱敏材料，缺失/截断明确表示。

## 用户消息直设的语义取舍

`[执行中]`配user_message=direct，会在正常消息获准接入时立即生效，无需Jev，但“谢谢”“查一下进度”也可能触发。此时它的准确含义是“本区当前请求正在处理”，不能据此宣称原业务已经开始施工。如果要坚持“只有确实接回了新任务才叫执行中”，将该事件改为jev；或者把直设前缀显示名改成“[处理中]”。用配置体现取舍，不增加中文关键词猜测器。

工具错误不自动等于整个任务失败；一次工具成功也不自动完成任务。上述判断继续交给语义分类或已验证的业务事实，不靠工具exit code硬映射。

## 状态与关闭的独立性

前缀项可选 `auto_close: true`，默认false：在有效状态选择命中该项后，交独立关闭模块检查，不直接归档，也不改变该项的direct/jev触发语义。延迟在该prefix的同级字段 `auto_close_delay_seconds`，不再有closure配置树或全局时长继承；不按display字符串写特殊规则，只有该项auto_close为true、两项收尾判断均yes、最终回复已送达且实际工作已收口才安排。若状态离开允许关闭的前缀，撤销旧候选。

任意新的人类活动或新工作先使旧自动关闭候选失效，这是关闭安全检查，不受标题触发开关影响。关闭能力只在最终回复已确认送达后允许建立候选；user/tool/assistant阶段事件最多更新事实或取消候选，不能触发实际归档。标题direct不代表关闭direct。

即使title的user_message关闭，也不能忽略新用户消息而按旧倒计时关区。`triggers`控制标题更新开销，不是撤销消息观察或关闭安全门。

每个会话按宿主事件生成递增代次；在Jev判断与异步标题写入前后核对代次、配置快照和目标。旧轮结果迟到不得覆盖新用户消息的direct状态。状态没变不PATCH；处理机器人自身thread_renamed事件不再次触发Jev。

## 缓存与前缀过滤

最小方向是正则过滤：Discord展示 `[状态] 业务标题`，模型侧会话标题仅保留业务标题。只过滤配置或持久归属记录中的受管理前缀，锚定thread标题起始，不删除业务编号、正文方括号或用户原话；业务标题被用户真正改名仍应正常反映。

优先在会话上下文构建与缓存键生成前规范化结构化chat_name，只改显示元数据，不改source路由身份。必须覆盖冷启动、已有会话、忙时消息、内部事件和重启恢复；默认在首次启用或明确重建边界接入，不宣称回溯消除已存在的缓存失效。

宿主源码的注意点：
- `pre_gateway_dispatch`早于鉴权；不能把在那里观测到消息当成改标题/发请求的权限，也不能假设冻结source可原地改。
- `post_gateway_admission`得到source字典快照，修改它不会自动修改宿主上下文。
- `llm_request`可改出站请求，但部分渠道的prompt_cache_key此前已经按instructions生成。仅删文字而留下旧内容哈希键，不能证明缓存路由稳定。若落在该层，应保持宿主作用域和用户显式键的语义，并验证最终system/instructions与宿主生成键同时稳定，不全局固定同一key。
- 三种provider报文形状（Chat messages、Responses instructions/input、Anthropic system/content blocks）分别核验；仅替换当前宿主生成的会话名称位置，不扫描全部历史或用户数据。

仍以公共插件接口实现为目标，不修改核心或猴补宿主。正则纯函数能证明字符串一致；完整宿主入站→prompt→出站key及真实cached/read tokens需另做端到端验证，不能用前者冒充后者。
