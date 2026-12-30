# 04 · Gateway、Ombre 与工具契约

[返回设计索引](../README.md) · [用例和里程碑](07-roadmap.md)

## 当前内嵌方式

[网关启动器](../gateway_lab/launch.py)通过 [mount_companion](../gateway_lab/embedded.py) 加载 Core。设备访问 `/api/companion/v1`，内部推理走进程内 ASGI 传输。网关日记沿用原服务，Lune 日报合并旧归档与新调用。内嵌配置支持 Ombre 召回，使用 `export_delay=None` 关闭自动写回。下文 P2、P3 记录不同阶段的隔离验证，单项通过不代表正式启用。[查看总架构](02-architecture.md)

## 先划清现有接口与拟新增接口

| 当前实现 | 对 Core 的影响 |
|---|---|
| Gateway 的 gateway/routers/anthropic_proxy.py 将 /v1/messages 交给预处理和归档。gateway/pipeline/steps.py 包含摘要、召回和时间注入等步骤 | 不能把 Core 拼好的整段上下文直接提交给原路径。X-Channel 标识上下文，X-Proactive 标识主动请求，都不能单独关闭整套处理 |
| gateway/routers/openai_proxy.py 按上游格式选择处理路径 | 改用 OpenAI 格式也不能保证绕过预处理 |
| gateway/services/archiver.py 在普通对话归档后可投递记忆；gateway/routers/usage_api.py 按已存助手行统计费用 | 只关闭归档会漏掉用量。须先分离计费和聊天存储 |
| gateway/services/mcp_client.py 注册的 MCP 来源限 job、admin；tool_registry.py 另有来源、写开关、参数和审计检查 | 需增加明确授权的调用路径。禁止冒充后台任务或管理员 |
| Ombre 的 app/server.py 提供 breath 和 POST /api/ingest-session，app/dreamer.py 处理反思 | 保留现有长期记忆服务。真实库只在正式切换或另行确认的隔离方案中使用 |

以下 **/internal/v1** 路径已在 Core 仓的 gateway_lab 隔离服务中实现子集。原网关仓库保持不动。集成前须分别安排兼容测试。在内部接口未就绪时显式失败，不能回退到生产聊天路径。

## P2 已实现的子集

- `cynthia/integration.py` 每轮构造一份固定系统前缀，包含人设和资料使用限制。历史按轮次从同一快照读取已选回答。本轮仅用最新用户文本调用至多一次 breath，查询和召回各限制 4000 字符。检索期限默认 2 秒，有状态 MCP 连接另留最多 1 秒清理会话。检索状态记为 ok、empty 或 unavailable。资料只加在最新用户消息的独立文本块中，下一轮不重复带入。当预算过紧时允许略去召回块，召回状态仅表示检索结果。
- 每次生成至多发起一次聊天推理，显式启用模型摘要时可另发起一次摘要推理。tool_names 为空，聊天默认预留 2048 token 输出。整轮生成期限 60 秒，推理 SSE 每帧上限 256 KiB，整条流上限 2 MiB。收到匹配的 end_turn 和完整 settled 回执才可提交非空终稿。无回执、截断或请求工具均不产生终稿。
- 推理前登记 pending，先结算再提交聊天。服务启动和每次对账结束 60 秒后检查未决项，跳过当前正在生成的尝试。GET 返回 202 或 404 则保留未决。200 只接受匹配的已结算回执。取消、出错或超限也可能收费。补账不会生成气泡、重发推理或投递记忆。暂未做预算预留、监控页合并和持续未决告警。
- 测试服务默认将用户原文与终稿的投递候选随终稿一起提交，默认延迟 60 秒。显式设为 None 停止新建候选和投递任务，已有待发项保留。未领取前可按轮撤回。领取后状态为 in_flight，成功为 delivered，主动撤回或服务端跳过为 skipped，明确失败为 failed，结果不确定为 unknown。当前 Ombre 接口对少于 20 个字符的 session_text 也会跳过。重启将 in_flight 标为 unknown，禁止自动补投。改答时冻结尚未领取的候选，成功后更换指纹、版本并重置等待时间。失败保留原答案和原期限。已领取、已投递或已撤回的记录不会自动补投。导出后的修订和删除仍需人工核对。
- 实验入口负责创建与关闭两个独立的 HTTPX 客户端。仅使用模拟传输。常规启动不读取网关或记忆服务地址。下文含后续阶段目标。

### 历史与记忆的实际范围

- `context.history` 从最近的完整问答倒序读取，最多取 12 轮且正文总计不超过 24000 字符。剩余较早问答最多取 8 轮，每条消息保留至多 96 字符。更远的历史仍在聊天库中。P2 将节选作为资料放在第一个用户文本块前。当前输入保留完整，系统前缀、当轮召回和节选不写成独立聊天消息。P1 固定模型只使用近期完整问答。
- 离线测试默认按序列化 system 和 messages 的 UTF-8 字节数估计输入。Window 可注入目标模型的计数函数。聊天测试窗口默认 131072，摘要窗口默认 32768，分别预留 2048 和 768 输出。实际供应商模板、额外协议字段和真实分词差异仍需在网关校验。聊天在固定内容之外预留至多 2048 且不超过余量四分之一的空间给可选资料。先移出最老的完整问答，再按可用空间加入有效摘要、召回和未覆盖的节选。
- `privacy.sensitive` 用本地规则识别部分密钥前缀、Bearer、带标记的密码和验证码。命中输入时跳过该轮的辅助摘要、召回与投递，命中回答时跳过投递，命中摘要输出时拒绝保存。主聊天和本地历史保留原文。规则可能漏检或误报，尚不覆盖所有隐私字段。
- 暂停状态由 SQLite 保存。暂停期间关闭新的 Ombre 召回，已经发出的召回若在登记推理前遇到暂停，返回资料也会丢弃。已登记的模型调用和已领取的记忆投递可能继续。暂停期间的消息仍会作为聊天历史进入后续上下文，后续回复也可能提及这些内容。
- 版本修改与记忆领取串行提交。已送达、在途或结果不明的版本在本地删除或换版后仍保留原指纹、状态和版本。核对列表不自动调用远端修订、删除或重试接口。

### 滚动摘要实验

现有 Gateway 的 `gateway/summarizer.py` 使用旧摘要和新增消息生成下一版，还会读取服务配置和尝试备用上游。Core 使用相同的增量思路，实验不加载这些配置。通过 `Services(summary=SummaryPolicy("economy"), ...)` 选择摘要模型，也可填主模型的引用。默认不启用。此项属于服务端测试配置，尚无客户端开关。

1. 出现移出窗口的问答后，使用 purpose 为 summary 的独立推理请求。单次默认从上个 through_seq 之后取最多 4 对合格问答，允许提前覆盖部分近期历史以减少调用，尽量留下最新两对原文。若最早一对单独也超出摘要窗口，则尝试两侧各 96 字符以内并标记 excerpt。仍无法容纳时仅使用可用历史，保留旧进度。
2. 请求只含专用指令和带 previous、pairs 的 JSON 文本，不含聊天人设、当轮召回和工具。前端只收到聊天推理字流。摘要单独占用一个 attempt_id，费用计入触发它的这一轮。默认等待最多 3 秒。超时或回执丢失时继续聊天，摘要费用未决期间停止新的摘要请求。按编号查账只补费用。
3. 缓存只有一个版本，记录摘要模型、覆盖的最后一个助手序号和正文。仅在任务仍有效、编辑计数不变且记忆未暂停时保存。不同摘要模型不复用旧摘要。聊天输入从原文和节选中去掉已覆盖部分。较长积压每轮仅推进一批，重建期间可能暂时缺少部分远期历史。
4. 改答、切换版本或删除已覆盖的问答时，同一事务清除缓存。删除后续问答再重答时，即使旧摘要仍存在，也不向模型回送覆盖当前答案的摘要。暂停期间禁用额外摘要调用与缓存注入，恢复后可继续使用有效的旧缓存。

## P3 已实现的隔离服务

- `gateway_lab.app.create_gateway` 必须显式传入独立 Bearer 凭证、用途对应模型集合、账本路径及模拟推理适配器。工具可传只读处理函数或隔离 MCP 注册表适配器，两者互斥。无旧聊天路由、用户设置、环境密钥加载或归档入口。实验解析器限制请求 256 KiB、工具请求 8 KiB。一个实例对应一个测试主体，尚无多租户权限或生产网络配置。
- `POST /internal/v1/inferences` 按 attempt_id 登记，run_id 与步骤另有唯一约束。账本只存摘要指纹、计费与授权元数据。先持久化回执再发 SSE。相同请求重放返回 202 或 JSON 回执，改内容返回 409，已接受但没有回执时保持未决。没有持久化 SSE 正文。规则模型一次返回完整数据。StreamProvider 逐帧转发临时文字，只在账本结算后发出工具和结束帧。
- Core 的 Services.tools 默认为空。显式选择 read-v1 的一项或两项模拟工具才允许 tool.request。网关对照本地处理函数再判断。GET /internal/v1/tools?purpose=chat 可列出可用项和参数 schema。Core 每次生成前取本地选择与网关清单的交集，要求只读标记和参数 schema 匹配。请求清单超时、格式不符或无授权时按纯文本请求。天气仅允许 city，日历仅允许有效的 YYYY-MM-DD 格式 day。read-v1 拒绝写工具、额外字段和摘要工具请求。
- 模型返回至多一条完整 tool.request，必须有相同 attempt_id 的已结算 tool_use 结束帧。内部示例为 `{"attempt_id":"a8-1","call_id":"id-0","name":"mcp.weather.forecast","args":{"city":"杭州"}}`。中间文本和结果只在本次生成期间用于组装续调请求，首个聊天编号保持为本次生成的取消凭据。启用工具后只在收到 end_turn 时发布终稿文字。普通文本推理继续逐片预览。
- `POST /internal/v1/tool-calls` 在上述请求上增加 `{"run_id":"weather-8","action_key":"once","toolset_revision":"read-v1","deadline":1800000000}`。deadline 为 Unix 秒，示例值需按测试时钟替换。网关授权自推理完成起有效 30 秒，Core 等待至多 5 秒。每个授权只执行一次。每个 run 最多两次读取，重复调用编号或同名同参停止。网关校验上一步冻结的请求、助手工具块和用户结果块的指纹，禁止续调时替换结果或更改前缀。结果最多 4096 字符，拒绝部分疑似凭证。工具结果仍是不可信数据，若模型在终稿引用了内容，引用可能进入历史与记忆。
- Core 在传输前登记 in_flight。取消、异常或中断后没有回执的动作标为 unknown。启动和定期对账仅通过 `GET /internal/v1/tool-calls/{action_key}` 补查状态与审计编号，不重发动作、生成答案或补投记忆。服务端没有回执时需保留未知状态。续调前重新核对生成归属和输入预算。记忆在本轮启用后中途暂停会阻止继续发送该轮冻结上下文。合成工具免费，工具费用、正式 MCP、外部写审批与真实付费重试仍未接入。

### P3 聊天授权与摘要池分次记账

- [隔离实验](experiments/p3-guards.md)使用候选补丁为指定的只读注册项增加 chat 来源。登记推理时保存授权版本，工具执行前和握手后核对同一版本、当前服务地址、工具白名单、风险与参数定义。撤权后重新授权会生成新版本。旧请求不能复活。已发送的调用无法撤回。
- 发送前明确拒绝时，内部工具接口返回 403 和带匹配 action_key、audit_id 的 failed 回执。工具在途失败且没有可信回执时返回 202。两者都会停止本轮，启动和定期核对只补查未知项。模拟源没有额外的远端执行回执，未知状态可能长期保留。
- SummaryPool 由测试网关显式启用。沿用 Gateway 的 resolve_summary_targets 排序与冷却，按站点和模型再筛选。默认最多调一次。实验显式配置两次，支持上限三次。仅在有已结算 failed 回执、适配器明确标为可重试且未输出文字或工具时切换。没有合格目标时返回零费用的本地失败，不调用默认聊天模型。
- 聚合回执携带 charges 数组，每个子项含独立 attempt_id、upstream、model、stop、billing、unit、amount_micros、input、output、cache_read 和 cache_write。父级金额和用量等于子项总和，模型与上游取最后一次。只允许同一单位。一次推理的多次调度只统计一次总额。普通单次回执可省略 charges。
- 适配器每次外发前登记编号，结算后才允许下一次调用。遇到读取超时、回执缺失或单位不匹配即停。内部凭证可用 `GET /internal/v1/inferences/{attempt_id}/dispatches` 查询已结算和未决分项。Core 在聚合回执齐全前显示总账未决，暂停新摘要，不自动重发。已结算但未送达 Core 的总账可通过常规查账恢复。实验没有真实供应商查账、自动补齐未决金额或总费用限制。

### 两种上游流式协议与计价

- `gateway_lab.providers.StreamProvider` 接收调用方注入的 HTTPX 客户端、协议、固定上游与模型、显式价格。实验只使用 MockTransport，不加载任何真实供应商配置。这里的 /v1/messages 和 /v1/chat/completions 是独立上游客户端的路径，禁止回送给旧网关聊天路由。
- OpenAI Chat Completions 以 stream_options.include_usage 请求账单，按序拼接单个函数调用参数。续调使用 assistant.tool_calls 和 role=tool 的 tool_call_id。Anthropic Messages 保留 tool_use 和 tool_result 配对，按内容块编号解析 input_json_delta。内部工具名的点转换为双下划线，按本轮清单反查。禁止平铺为聊天文字。
- 成功需有匹配的消息编号和模型、明确结束原因、有效用量以及 [DONE] 或 message_stop。损坏或缺结束帧时不执行工具，费用保持待核对。完整账单伴随错误参数时可按失败结算。分片 JSON 拼合后拒绝重复键。一次仅允许一个工具、单候选和普通文本内容。尚未支持并行调用、Anthropic thinking 块、OpenAI Responses 或中转站自定义字段。
- `Price.from_gateway` 复用原网关 resolve_price 的手填、令牌分组与站点价格优先级。缺价或单位不明时拒绝配置。按次定价或按每百万 token 的四项单价计算。OpenAI 从 prompt_tokens 减去 cached_tokens，Anthropic 单列未缓存输入、缓存读取和创建，用最终 output_tokens 取代开始帧的初值。用十进制按次四舍五入为单位的百万分之一。当前单一缓存写单价，未适配时长分档或汇率换算。合成价格与原网关对照通过，实际扣费未验证。

### 模拟写入的独立批准

- 只有在启用 sandbox-note-v1、配置唯一审批设备和独立内部审批凭证后才可使用 lab.notes.create。网关拒绝在该模式中加载 MCP 或注册任意写处理函数。目标固定为临时 SQLite 笔记本，正文为 1 至 300 个可打印字符，并筛查部分凭证格式。正常启动不开放该功能。
- [设备审批](03-data-api.md)通过后，Core 用独立凭证调用 POST /internal/v1/approvals，网关校验模型授权，记录完整调用的指纹。普通内部推理凭证不能签发批准。实际执行仍通过 /internal/v1/tool-calls，审批编号、参数、目标、版本、调用与动作编号和截止时间全部绑定。每次批准仅对应一次零工具费用的本地写入。
- 网关在同一事务中登记动作、插入一条笔记并保存回执。并发重放返回原审计结果。批准凭证失效时登记未执行，写入后丢回执时只查账，不补写。该保证限于同一 SQLite 事务，不能外推给真实邮件、日历或其他外部写入。审批等待 15 秒，工具执行截止时间为提案创建后约 24 秒，受网关原有 30 秒授权上限约束。

## 模型调用

Core 向 Gateway 发起 `POST /internal/v1/inferences`。只允许隔离网络上的应用凭证，按环境区分，服务端校验用途、模型白名单和上限。对公网及普通客户端密钥拒绝访问。内部采用结构化消息块，保留工具调用 ID；Gateway 做供应商协议转译。

```json
{
  "run_id":"weather-8",
  "attempt_id":"a8-1",
  "purpose":"chat",
  "model_ref":"demo",
  "policy_version":1,
  "system":[{"type":"text","text":"测试角色。仅使用已核实的信息。"}],
  "messages":[{"role":"user","content":[{"type":"text","text":"明天出门需要伞吗？"}]}],
  "toolset_revision":"read-v1",
  "tool_names":["mcp.weather.forecast"],
  "max_output_tokens":512,
  "stream":true
}
```

测试工具名仅作示例。Gateway 以指定版本查工具清单，按稳定顺序生成 schema；版本不匹配返回 409，禁止悄悄扩权。模型工具别名和内部命名空间由确定映射转换。聊天每次推理独立编号。摘要池另以父编号关联各次上游尝试。首版关闭自动付费切换。调用中断后可用 `GET /internal/v1/inferences/{attempt_id}` 核对状态与账单。重复 attempt_id 同内容返回已有状态，异内容拒绝。

| 上游事件 | Core 行为 |
|---|---|
| text.delta | 显示临时片段，按 attempt_id 隔离 |
| tool.request | 按 call_id 聚合完整参数，等到明确的工具结束标志后再验证。半截 JSON 不执行 |
| inference.completed | stop 为 tool_use 时执行本批工具并续调，为 end_turn 时才可提交终稿。达到输出上限标未完成 |
| inference.failed / 连接中断 | 记录失败、已知用量和是否需要对账。收到部分文本或工具调用后不静默换上游 |

同一 run_id 在这一轮的所有上游调用间保持不变。工具续调携带前序完整的工具请求和对应结果，不能只发一段天气文本。每轮模型响应只在收到协议终止事件后生效。

**计费与历史的原子性。** Gateway 先以 attempt_id 登记受理，转发后独立结算。Core 即使在提交终稿前崩溃，也能用未决 ID 对账。原监控页按 assistant 行统计，保持原样。内嵌实验由 Lune 日报在读取时合并旧归档和新账本，不为兼容统计虚构聊天行。内部调用不参加旧聊天重生成去重、记忆写入或保活请求重放。

每次尝试返回或可查询独立回执。例中数值为测试数据，金额单位为元的百万分之一。

```json
{"attempt_id":"a8-1","stop":"tool_use","model":"fixture-1","upstream":"local","input":210,"cache_read":1024,"cache_write":0,"output":25,"unit":"CNY","amount_micros":12000,"billing":"settled"}
```

Gateway 以独立用量记录支持查询，Core 保存关联与预算副本。已有统计字段 cost_usd 的历史口径实际为人民币，部分上游按积分计价。新协议显式标记单位，积分与金额分账。旧监控与新账本按唯一请求来源汇总，禁止双计。发现缺价、费用未决或单位不支持时，禁止继续依赖该额度的自动付费动作。

## 上下文和缓存归属

1. Core 每轮冻结人设版本、模型策略和允许工具集。稳定前缀含核心人设、固定约束和按名排序的工具定义。禁止从网页、聊天正文或记忆提取系统指令。
2. Core 管理滚动摘要和覆盖位置，初期短对话直接使用完整上下文。达到模型输入预算时，从最老的完整轮次生成带 through_seq 的摘要，提交前校验版本。保留近期原文和本轮所有调用与结果配对。旧摘要失效时重建；不足以容纳当前轮时提示缩小输入，不截断工具对。
3. Core 在真实用户话题上按需召回一次，加入少量有来源的记忆、相关未完事项和必要的设备信息。频繁变化的时间、心情和临时数据放在尾部。续调工具时复用同一快照。核心人设不依赖召回成功。
4. Gateway 只做传输必需的协议、容量与缓存处理。评估复用 gateway/pipeline/cache.py 中的稳定分段及断点限制。内部模式跳过 Seamless、全局时间线拼接、BP2 摘要注入、第二次召回、主动识别和自动喂记忆。Core 管摘要语义，Gateway 管供应商缓存标记。
5. 用同一份合成对话比较冷启动、连续三轮、工具续调、仅时间变动和更换模型。记录实际输入、读写缓存、输出、首字延迟和费用。命中率沿用网关口径，读缓存除以未缓存输入、写缓存和读缓存之和，分母为零时记无样本。跨模型不假设共享缓存。

## 工具由网关挂载，Core 决定调用时机

`GET /internal/v1/tools?purpose=chat` 仅返回该凭证、该用途下有效的工具及版本。Core 进一步按主人授权、设备在线状态和预算过滤。自主管理计划等内部状态变更由 Core 校验和提交；需要给模型作为工具使用时，统一经受限注册入口，不能直接执行任意数据库操作。

`POST /internal/v1/tool-calls` 接受 run_id、call_id、action_key、toolset_revision、name、args、deadline 和可选 approval_id。Gateway 重新判权、查重、校验 schema 并写脱敏审计，返回审计 ID、状态、受限结果和可选费用。通过 action_key 查询回执。动作键由服务端分配，重试沿用，生成新 call_id 不代表重新获得执行授权。

- 隔离演示只放行天气与日历两个模拟只读工具。正式环境默认拒绝，按用途单独配置。读取健康、位置或私人邮件还需主人限域授权。外发、删除、消费和服务器变更逐次批准，后台不能代批。
- 审批只绑定一次具体动作、参数摘要、对象、最高费用与有效期。改参数、过期、暂停或撤权均需重新评估。开启某个写工具不能连带放开其余写操作。
- 回执未知时先查再决定。上游不支持幂等时，网络层无法保证外部副作用只发生一次。结果不明的写操作不自动重试。网页和工具返回仅当数据处理，限制体积、时长与轮数，循环相同请求无新结果则停止。
- 手机工具后期通过已配对的反向连接转发，保留同一 action_key。系统权限、字段范围、时效由手机再次确认。设备离线返回 unavailable，超时指令不上线补执行。

## Ombre 提交与反思

**读取。** breath 的查询分支会调用 bucket_mgr.touch，修改 last_active、activation_count 并可能影响邻近记忆，还可能触发事件通知。开发不直接查询正式 Ombre。模拟召回超时则继续无召回对话，活动页标出降级，不能声称“记得”。

**写入。** 真实用户输入与选定终稿在完成事务内形成一份候选。默认建议延迟 60 秒，期间改答用新版替代，删除或撤销取消待发。仅提交可记忆的交流，排除内部提示、工具原始内容、未批准的敏感字段、测试与后台合成消息。主动消息单独进入对话，用户回应后才考虑形成真实交流。已有记忆受更正时提交关联修订，禁止把换版本当成全新事实重复追加。

**回执。** 独立 worker 向测试库的 /api/ingest-session 提交 session_text 和每个候选独有的 fingerprint，不能用全会话同一个指纹。接口可返回 created、merged 或 skipped。当前去重依赖可用的数据库，不能假设跨服务幂等。读超时可能仍在处理，记 unknown，不补调 hold。正式自动重试写入前需要可查询的持久幂等回执，否则只允许人工核对。记忆失败不撤回聊天。

**调度。** Dreamer 由 Ombre 管理。现有网关按成功投递对数触发的逻辑不会自动覆盖新路径。初期保留 Ombre 日调度并核实启用状态，按对数触发另行设计单一计数来源。Feel 可供后续状态评估，不把自省感受写成用户亲口陈述。

### 隔离记忆回执

`ombre_lab.create_app(path, brain, token)` 为独立 ASGI 实验服务。仅当显式注入 `Ombre(brain, receipts=client)` 时提交和核对走此服务。MCP 仍直连隔离 Brain。回执服务使用单独的内部 Bearer 凭证，调用 Brain 时由独立上游客户端提供 X-Brain-Token。常规入口未启用。禁止直接公开 Brain 和反思钩子。

- POST /internal/v1/exports/{fingerprint} 的路径编号为 32 位小写十六进制，正文示例为 `{"session_text":"【用户】周六去观星。\n\n【助手】记得带望远镜。"}`。SQLite 在调 Brain 之前登记完整编号、原文 UTF-8 的 SHA-256 和 unknown 状态，不存原文。相同编号和正文重放时只返回当前状态。正文不同或前 16 位与另一编号冲突时返回 409。没有跨网络持有数据库锁。
- GET 同路径不携带正文。两种方法均在终态时返回 200，例如 `{"fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","state":"delivered"}`。未决返回 202，查无记录返回 404。Core 仅接受编号匹配的 delivered、skipped、failed。匿名访问返回 401。
- Brain 的 items 与 created 加 merged 必须一致，部分成功、字段异常或 already_fed 保留 unknown。旧接口的 no memorable content 也可能来自模型解析失败，skipped 无法说明具体原因。丢失 Core 侧响应后只查询回执。登记后若服务中断、Brain 超时或写入后未记录结果，会一直未决，需人工核对。禁止自动补投。更换或丢失回执库、绕开该入口、换编号提交均不受此去重保护。
- 原始接口与候选补丁差异见[隔离验证](experiments/ombre.md)。回退时停用实验实例并保留账本备查，勿将未决写入改投旧接口。

### 长问答全文入口

Core 和 ombre_lab 均通过 `Ombre.ingest` 选择路径。包含角色和分隔符的一轮问答长度不超过 4000 个 Unicode 码点时沿用 /api/ingest-session。长问答只请求 POST /api/ingest-session/full，仍使用 X-Brain-Token、session_text 和 fingerprint。原版 9668bdf 没有该路由，须在隔离副本应用[候选补丁](experiments/ombre-full-session-9668bdf.patch)。测试配置示例如下。

```yaml
dehydration:
  full_session_max_bytes: 98304
```

该配置只限制本轮问答正文的 UTF-8 字节数。未配置时全文路径拒绝处理。模型窗口、提示词、输出和费用另计。入口保留原文，不拆分问答。全文提取关闭 SDK 自动重试，仅首次 JSON 无法解析时允许一次全文纠错，每次最多 512 个输出 token。无法确认完整结果时不采纳残缺条目。后续打标、合并、嵌入仍可能各自调用模型。

下例的模拟问答共 56000 字节。Core 先验证编号和字节数，再核对 items 是否等于 created 加 merged。明确返回空数组时可标记 skipped。

```json
{"fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","input_bytes":56000,"items":1,"created":1,"merged":0}
```

404、403、413 表示服务没有该入口、拒绝访问或超过容量，记 failed。缺失或不匹配的回执、提取异常返回 502、部分入库等记 unknown。两种状态都不降级到旧路径，不自动补投。回执核对继续使用原编号，独立服务与客户端协议不增加正文字段。Gateway 摘要池的轮询规则不变。

## 可选心情分析

Core 通过 `Services(..., mood_models=("economy", "demo"))` 向主人开放两个引用。内部网关的 models 需额外声明 mood 对应的引用集合，create_gateway 接受 `mood_providers={"economy": cheap, "demo": primary}`。其中 primary 可复用主聊天的 StreamProvider。映射必须完整，不能缺省回退到更贵的模型。测试使用合成响应。正式上游、额度和可用性尚未配置。原多上游摘要池只接收 summary。

一轮首次成功提交时登记一次心情任务，工具中间步和改答不新增任务。独立工作协程按轮次串行执行，读取首版问答，每侧最多取首尾各 600 字及节选标记，另附先前的结构化心情。无历史原文、人设、额外记忆检索或工具。含已知凭证标记、隐私暂停或启用前提交的消息跳过。标记识别不能覆盖所有隐私信息。选择模型会把本轮节选交给对应上游。

调用使用 purpose 为 mood 的内部推理契约，最多 384 个输出 token，超时 15 秒。先登记账单，收到结算回执后才允许应用通过校验的增量。失败保留接触时间，模型结果不生效。切换模型、暂停记忆或关闭心情后作废未完成任务。已发出的请求无法撤回，仍可对账。服务重启只恢复未派发的队列，进行中的任务记为 interrupted，后台仅查询回执，不自动重发。

按近 200 次有效接触顺序重算。即时变化向底色衰减的半衰期为 2 小时，底色半衰期为 72 小时。情绪各有衰减速度，牵挂持续到解除、替换或对应记录移出窗口。删除时保留后续已判断的增量。用户明确要求暂不打扰且模型识别成功时，两个主动检查最多暂缓 12 小时，明确恢复可提前解除。模型分析未结束时暂缓检查。仍保留安静时段、聊天间隔和心情唤醒日限。检查只记录建议，不发送消息。

v11 迁移要求 SQLite 3.35 或更新版本。迁移在事务内扩展 usage 的 purpose 约束并增加 mood_jobs，不导入历史聊天。正式使用前备份，旧程序回退需恢复旧库。

## 自主联系判断的网关接入

`mount_companion(..., outreach=adapters)` 接收 cynthia.outreach.Adapters。以下仅为组装示例。Endpoint 的 binding 是原生来源名，必须对应唯一已绑定的私聊设备。渠道 `cynthia` 对应主人的 Lune。ready 只读本地适配器就绪状态，不能试发消息。可用表示具备联系条件，不能推断主人正在看手机。所有真实平台桥接仍待接入。

```python
adapters = Adapters(
    {"cynthia": Endpoint("phone", cynthia_ready),
     "telegram": Endpoint("telegram-private", telegram_ready),
     "wechat": Endpoint("wechat-private", wechat_ready),
     "qq": Endpoint("qq-private", qq_ready)},
    readers={"diary": diary_signal, "todo": reminder_signal,
             "calendar": calendar_reader(read_authorized_intervals),
             "memory": memory_reader(read_snapshot)},
)
```

gateway_lab/contact_sources.py 从网关最近十项日记中识别 24 小时内的记录和“待跟进”标签，查询未来一小时内有效的网关提醒。没有编辑日记、执行计划或发送提醒。日历适配器需要宿主提供未来一小时内的忙碌时段，记忆适配器需要只读快照中的 review_at、expires_at 和 resolved，时间为 Unix 秒。当前这两类来源只使用合成数据。禁止使用会回写活跃度的正式召回代替只读快照。

单个读取超时 2 秒。模型只接收限定信号及渠道名。配置 Services.outreach_models 及内部网关 models 中的 outreach 清单和同名 outreach_providers 映射，可显式复用主模型。单次最多输出 96 token，等待 12 秒，禁用工具。决策仅允许 channel 和可选的 basis 枚举。不得通过旧聊天归档或摘要池转发。回执沿用 usage 账本，purpose 为 outreach。SQLite v12 在事务中扩展用途并新增 contact_reviews。正式升级前需备份，旧程序回退需恢复旧库。

## 隔离副本与本地推理

`gateway_lab/connected.py` 从网关副本的指定上游配置解析站点、模型、密钥组、计价和币种，要求明确的站点名及模型名。只接受进程内 ASGI 模型端点，不回落到普通代理，不请求外部服务。临时文件提供人设，include_portrait 可选读取 Ombre 副本的 /api/portrait。客户端使用副本的 MCP breath，关闭记忆投递。检索可能改变副本的活跃度，禁止传入正式记忆服务。

联调脚本只复制两个可信仓库中的 Python 源文件，在临时目录创建全新的配置和合成记忆。推理使用 Qwen3-0.6B Q4_K_M GGUF、llama-cpp-python 0.3.16 和 CPU，OpenAI 格式通过进程内适配器传递。决策使用 JSON 语法限制在 Lune 和等待之间，聊天及草稿为自由生成。Ombre 的记忆提取、向量和时间场景使用测试数据。模型会受到权重版本、硬件和解码行为影响，允许其选择等待。该实验不能替代角色表现、生产时延或费用的验证。

安装 Core、网关和 requirements-ombre-lab.txt 所列测试依赖，另装 llama-cpp-python 0.3.16。准备本地 GGUF 后在仓库根目录执行以下命令。代码不下载模型或上传任何数据。

```bash
python -B -m tests.check_connected ../cynthia-gataway ../cynthia-omber-brain "$QWEN3_GGUF"
```

本次权重 SHA-256 为 ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a。临时模型和依赖位于工作区外，不在仓库中。联调默认验证合成记忆进入聊天请求、画像与人设生效、渠道选择、正文草稿、消息总数与三类费用。未调用真实平台。

可选参数 `--scenario packing` 使用另一个合成场景。默认允许模型选择等待或草稿被拦截，并在上述情况下验证草稿列表为空且未投递。加 `--require-draft` 时必须生成并保留一条草稿才通过。普通聊天、决策和草稿使用同一份本地权重。自动复查的定时、取消、合并和状态迁移另由 tests.test_outreach 的可控模型响应验证。
