# 03 · 数据与客户端协议

[返回设计索引](../README.md) · [服务接口](04-integrations.md) · [验收用例](07-roadmap.md)

**0.9** 的资料、引用、工具、提问卡片与转写见[增量协议](api/companion-v1-0.9.md)。以下保留 0.8 基础协议。下文的 `/v1` 路径相对 Core 根地址。网关内嵌模式加前缀 `/api/companion`，例如 `GET /api/companion/v1/usage/latest`。Lune 的渠道 ID 保持 `cynthia`，旧配置键和包名继续兼容。

本页同时收录设计目标、分阶段协议和迁移记录。早期的目标表结构与请求样例不等同于当前可用接口。改动前核对 [API 路由与权限](../cynthia/api.py)、[网关挂载](../gateway_lab/embedded.py)、[Android 请求](../android/app/src/main/java/app/ccr/mobile/Gateway.kt)及[验收范围](07-roadmap.md)。示例 ID 和金额均为虚构值。

## 一、如何表示一条连续对话

服务端生成不可猜测的记录 ID。每条业务记录归属一个 owner，首版只配置一名主人、一条 private 会话。时间存 UTC，界面和日界线用用户设置的 IANA 时区。消息排序用服务端序号，不信任手机时钟。

| 表 | 核心字段 | 约束与查询 |
|---|---|---|
| bindings | id, owner_id, channel, external_account, peer, device_id, scopes, revoked_at | 外部账号和私聊对象唯一绑定。撤销后拒绝收发及补拉 |
| conversations | id, owner_id, next_seq, next_event, revision | 每个主人一行。写入时分配序号，消息新增、删除或选择回复版本均推进 revision |
| messages | id, conversation_id, seq, binding_id, external_id, role, content, reply_to, turn_id, version, state, created_at | 唯一 (conversation_id,seq)；入站唯一 (binding_id,external_id)。索引按 seq 逆序翻页 |
| turns | id, conversation_id, trigger, input_ids, base_revision, policy_version, persona_version, status, lease_until | input_ids 有序。每会话最多一个前台生成任务运行。每轮最多一条最终助手消息 |
| events | conversation_id, event_id, kind, entity_id, version, data, created_at | 唯一 (conversation_id,event_id)。持久化状态变化，避免复制敏感全文 |
| cursors | binding_id, conversation_id, applied_event, read_seq | 每设备一行。已同步与已读分别推进 |
| deliveries | id, message_id, binding_id, state, remote_id, attempts, expires_at | 唯一 (message_id,binding_id)，按状态和到期时间索引 |
| summaries | id, conversation_id, through_seq, source_revision, text, valid | 覆盖至完整轮次。源内容变更时作废受影响的摘要 |
| memory_exports | id, turn_id, answer_version, state, next_at, receipt, error_code | 唯一 (turn_id,answer_version)。延迟执行前检查选中版本 |
| tool_runs | id, turn_id 或 wake_id, call_id, action_key, name, args_digest, decision, state, receipt | action_key 唯一。外部副作用请求与结果落库，可查未确认操作 |
| usage | attempt_id, turn_id 或 wake_id, purpose, model, unit, reserved, settled, state | 每次模型或付费工具尝试唯一。索引 (purpose,unit,created_at) |

补充表见[自主生活](05-life.md)。通用字段省略了 created_at、updated_at 和外键。使用 SQLite 外键、WAL 和短事务；带有未知结果的动作和租约扫描需有索引。写锁只覆盖状态变更，不能跨模型调用、工具请求或用户审批。

**三个编号不能混用。** seq 是消息位置；event_id 是同步变化的位置，原消息被删除时也会产生新事件；attempt_id 标识一次内部推理，摘要池的每次实际调度另有独立编号。一个问答可能有两条气泡、十次状态变更、三笔模型费用。

P1 实际迁移在 `cynthia/store.py`。单库单会话，设备由启动参数绑定；消息 seq 与持久事件 id 由 SQLite 分配。v1 实现 turns、events、messages。v2 新增 usage、memory_exports 和 deployment。v3 增加回复版本、重新生成请求、删除标记和持久记忆开关。v4 新增 rolling_summary、轮次错误码和用量用途与延迟字段，旧用量归入 chat。revision 在消息插入、换版或整轮删除时递增。已存在的 v1 数据库归为 mock 模式，迁移保留原消息，不追投历史。integration 只用独立库。应用启动先检查模式，避免用错误的服务恢复队列。

## 二、最小 HTTP 协议

正式环境仅通过 HTTPS 接入。P1 限本机 HTTP 回环地址，以两个临时 Bearer 令牌模拟同一主人的设备。每台设备单独配对，使用可撤销、有期限的令牌。APP 令牌仅用于 Core。主人身份从服务端绑定推导，客户端不能指定 owner、system、完整历史、工具权限或供应商地址。管理和审批需独立权限。平台适配器先验证平台来源与绑定，再调用相同的应用层方法。

| 阶段 | 请求 | 响应与行为 |
|---|---|---|
| P1 | POST /v1/messages | 本地消息 ID 必填。首次 202，重放 200 返回相同 message_id 和 turn_id |
| P1 | GET /v1/messages?before_seq=43&limit=40 | 不含边界，取最近 N 条后按 seq 升序返回。首次省略 before_seq，同一读快照带 cursor、revision、has_more |
| P1 | GET /v1/events?after=81 | SSE，返回游标之后的持久事件并继续订阅。支持 Last-Event-ID，恢复时优先使用该头 |
| P1 | GET /v1/turns/t7 | 状态、关联输入、最终回复 ID 或失败码，运行中可返回暂存片段 |
| P1 | POST /v1/turns/t7/cancel | 幂等取消，已完成则返回最终状态。已执行动作不会自动撤销 |
| P2 | POST /v1/turns/t7/regenerate | 对最后一轮已完成问答重新生成。首次 202，相同设备和请求编号重放 200 |
| P2 | GET /v1/turns/t7/answers | 返回当前 version 和按版本号递增的 answers，每项含 version、content |
| P2 | POST /v1/turns/t7/select | 选择已有回答作为新版本。返回更新后的轮次，不调用模型 |
| P2 | DELETE /v1/turns/t7?version=2 | 按当前版本删除整轮及其所有回答，返回状态 deleted |
| P2 | GET 或 PUT /v1/memory | 读取或设置 Ombre 暂停开关。响应含 paused 和已领取的写入数 in_flight |
| P2 | GET /v1/memory/review?before_seq=43&limit=40 | 倒序分页返回待人工核对的记忆投递元数据，含已删除问答的关联编号 |
| P2 | GET /v1/turns/t7/activity | 返回本轮 usage、tools 数组和 memory 元数据，无候选时 memory 为 null。仅限注入测试服务的应用 |
| P2 | POST /v1/turns/t7/memory/skip | 仅撤回 pending 候选。返回上述字段及 withdrawn，只有本次成功撤回才为 true |
| P3 | GET /v1/turns/t7/approval | 指定审批设备查看待确认的模拟笔记，无待办时 pending 为 null |
| P3 | POST /v1/turns/t7/approval | 同一设备提交 approval_id 和 approve，过期或重复提交返回 409 |
| P4 | POST /v1/cursors | 上报本设备 applied_event 和 read_seq，单调递增，不能越过服务端最新位置 |
| P5 | GET /v1/activities?before_id=100&limit=30 | 主人查看活动及费用。按 ID 倒序翻页 |
| P5 | GET /v1/settings/life · PATCH /v1/settings/life | 返回生效版本与实际模型映射。更新带 If-Match，冲突返回 412 |
| P5 | POST /v1/life/pause · POST /v1/life/resume | 应急暂停优先于运行快照。恢复不补发过期问候 |

显式启用[隔离记忆回执](04-integrations.md#隔离记忆回执)后，Core 启动和每次核对结束 60 秒后可按编号查询 unknown 项。暂停时不领取新一批查询。已确认的回执仅更新原记录状态，保留版本和删除信息。旧版已投递内容仍标记 needs_review。客户端可重读 activity 或 review 查看状态，不产生新的聊天事件或补投。

问答超过 4000 字符时，记忆投递需要[Ombre 全文入口](04-integrations.md#长问答全文入口)。旧服务没有该路由、未启用或超出容量时，activity 中 memory.state 为 failed。回执缺失或覆盖范围不匹配时为 unknown。两者都保留聊天终稿，不自动重发。投递状态只反映接口处理结果，无法证明模型保留了每个事实。

P3 离线服务的 activity 增加 tools 数组，无工具记录时为空。每项有 generation_id、attempt_id、next_attempt、name、state、audit_id、created_at 和 decision。decision 为 approved、denied、expired 或 null，实际执行结果看 state。generation_id 是本次生成的首个聊天尝试编号，客户端取消仍用它。attempt_id 是请求该工具的推理编号，next_attempt 是收到结果后发起的下一次推理编号，未续调时为空。工具状态包括 in_flight、completed、failed、unknown。工具成功与聊天完成分别判断。活动记录不返回调用参数、原始结果或动作键。usage 可含实际上游标识 upstream，旧数据缺失时为空。v6 在每项 usage 中增加 charges 数组。聚合回执到齐时列出摘要池各次尝试，旧记录和无明细的单次调用返回空数组。金额汇总沿用 usage 顶层金额，charges 只用于展开核对。未决时顶层金额为 null。工具启用时中间文字保持私有，客户端以最终消息事件为准。

P2 测试的两个绑定都代表主人，都能查本轮和撤回。尚未生成候选时调用 skip 不会预先禁止未来投递。已开始投递时也不能撤回。费用和记忆状态独立于聊天事件，通过 activity 查询。usage 每项含用途 purpose（chat 或 summary）、模型、尝试编号、召回状态、计价单位、金额及用量。同一轮可能含多次改答与摘要，按 attempt_id 区分。未决金额为 null。first_delta_ms 从调用内部网关开始计到收到第一段非空文本，未计入排队、检索等流程，补账时没有首字样本。cache_ratio 取读缓存量除以未缓存输入、缓存读和缓存写的总和，缺少样本或分母为零时为 null。memory 含 id、turn_id、due_at（Unix 秒）、state、对应的回答 version 和 needs_review 标志。状态含义见[服务接口](04-integrations.md)。

### 临时笔记审批示例

仅限显式启用模拟审批的服务。指定绑定设备轮询 GET /v1/turns/t7/approval，响应禁止缓存。测试中每次最多等待 15 秒，审批等待占用单会话生成队列。下例时间为示意值。

```json
{"pending":{"turn_id":"t7","generation_id":"a1","approval_id":"01ab23cd45ef678901ab23cd45ef6789","name":"lab.notes.create","args":{"notebook":"sandbox","text":"合成便签内容"},"expires_at":1800000015,"execution_deadline":1800000024,"tool_amount_micros":0}}
```

批准时 POST 到相同路径，拒绝时将 approve 设为 false。只能提交以下两个字段，不能更改内容。其他绑定设备返回 403。收到 `{"received":true}` 仅代表收到了决定，执行结果需查看 activity。工具本身免费，推理单独计费。

```json
{"approval_id":"01ab23cd45ef678901ab23cd45ef6789","approve":true}
```

拒绝、过期或审批凭证失效会结束本次生成。重新生成需要重新审批。等待期间取消或重启会丢弃待批请求。已写入的笔记不会随取消或删除聊天自动撤回。等待期间的提案仅保存在内存，普通活动记录不返回参数。独立笔记表保存用户批准的正文，实验退出时随临时库清除。

### 消息示例

示例中 APP 发送 `POST /v1/messages`，令牌决定设备身份。

```json
{"client_message_id":"phone-0007","content":"我下午三点去面试。","reply_to":null}
```

服务端在一个事务中插入消息、分配序号、加入生成队列、写入事件，提交后才回执。

```json
{"message_id":"m41","seq":41,"turn_id":"t7","state":"queued","event_id":81}
```

事件 81 是本次入站的 message.created，接收回执里的 event_id 用于关联。客户端不能仅凭 POST 回执推进同步游标，否则可能跳过另一端刚发来的消息。JSON 中的 id 对应回执的 message_id。

同设备同键同内容直接返回原记录。键相同但内容或引用改变返回 409。相同文本用不同键可正常发送两遍。平台消息使用平台账号、私聊对象和原始消息 ID 组合去重。401 表示凭证无效，403 表示未绑定或作用域不足，422 表示内容无效，429 需按 Retry-After 退避。失败载荷仅返回错误码、可重试标志和 trace_id。

### 输入超限

固定系统指令和最新消息在预留输出后仍超限时，轮次的 error_code 为 context_overflow。客户端应提示缩短输入，原文留在时间线。此次生成不请求模型、检索或记忆投递。重答遇到此错误时保留之前的有效回答。摘要输出只供组装模型输入，事件流和 activity 不返回摘要正文。

### 改答、删除与记忆暂停

两个本地绑定都代表同一主人。版本与删除操作同时支持离线固定模型，activity、memory 和 memory/skip 路径需要注入 P2 测试服务。所有路径都要求认证。

1. 假设最后一轮 t7 当前 version 为 1。向 `POST /v1/turns/t7/regenerate` 发送 `{"version":1,"request_id":"phone-r1"}`，返回 turn_id 和新 attempt_id。键限定为同一轮、同一设备，重放沿用此编号。旧版本与请求键混用、基准版本过期或目标非末轮时返回 409。重试请沿用原键。重新生成前一版仍在时间线，提交成功才以相同消息 ID 和 seq 更新至 version 2。生成请求使用新的 run_id，费用另记。
2. 取消本次重新生成时，用 `POST /v1/turns/t7/cancel?attempt_id=a2`，其中 a2 换成上一步返回的值。取消、失败或运行中重启会恢复原答案。GET 轮次的 state 回到 completed，regeneration 标识最近一次改答状态，attempt_id 表示最近尝试。原尝试的历史事件保留原编号。
3. 向 `POST /v1/turns/t7/select` 发送 `{"version":2,"target_version":1}`，返回 version 3，后续轮次使用版本 1 的内容。切回旧版不改写后续已完成的聊天。存在正在读取历史的生成任务时，修改该历史返回 409。切回、成功改答产生 message.updated。重放旧事件时只附当前选中正文。
4. `DELETE /v1/turns/t7?version=3` 清除问答正文、旧回复版本和待发内容。运行中或排队中的目标需先取消。已删除目标重复删除不会新增事件。补拉时每条已删除消息只返回 message.deleted 和 id、turn_id、seq、version，接收端按 ID 移除。原消息编号和入站键仍保留，重复投递不能复活该轮。删除不追溯擦除其他消息中引用的文字、设备副本、历史备份、SQLite 底层残留或已发送给外部服务的内容。
5. `PUT /v1/memory` 接收 `{"paused":true}` 或 `{"paused":false}`。暂停会跳过全部待发候选，正在排队和生成中的轮次以及暂停期内新轮次不再投递。已发出的请求不能收回。恢复不重放。开关仅控制 Ombre，聊天和模型上下文照常工作。memory_disabled 标识该轮已被排除。已送达或可能已送达的过期版本标 needs_review 为 1，review 接口还列出所有 unknown，不返回聊天正文。

### 一次重连

手机本地已应用事件 81。在 `GET /v1/events?after=81` 上可能收到以下内容。每个持久事件带 id，临时字流不带 id。

```text
id: 82
event: turn.started
data: {"turn_id":"t7","attempt_id":"a1"}

event: text.delta
data: {"turn_id":"t7","attempt_id":"a1","part":1,"text":"祝你"}

id: 83
event: message.created
data: {"id":"m42","seq":42,"turn_id":"t7","role":"assistant","content":"祝你顺利。结束再聊也行。","version":1}

id: 84
event: turn.completed
data: {"turn_id":"t7","message_id":"m42"}
```

持久事件存实体引用，发送时按权限加载当前版本；删除后只返回墓碑。客户端以 message_id 和 version 覆盖预览，禁止把最终全文再拼到字流尾部。乱序或跨 attempt 的片段丢弃。缺片段就读轮次快照或等待终稿。客户端提交本地变更后再保存游标。需要手工控制断线重连的客户端以已提交游标新建连接。

若手机在 82 后退出，重连补 83、84 以及后来其他渠道的变化。订阅先读持久日志再追增量，以数据库位置消除“读完历史到开始监听”之间的空隙。超过事件保留窗口返回 410，重取快照和 cursor，清理旧缓存、按需翻页，不重新发送用户消息。

## 三、跨端接话的最小样例

下表承接上面的 m41 和 m42。测试客户端 B 模拟 Telegram。外部平台和手机各自的消息号可能相同，必须带上绑定身份。

| seq | 消息 | 渠道 | 服务端行为 |
|---|---|---|---|
| 41 | m41 · 我下午三点去面试。 | 手机 A | 输入归入 t7 |
| 42 | m42 · 祝你顺利。结束再聊也行。 | Core → A | 完成 t7，手机退出 |
| 43 | m43 · 结束啦。 | 私聊 B | 输入归入 t8。装配时取到 m41、m42 和 m43 |
| 44 | m44 · 辛苦了！面试感觉怎么样？ | Core → B | 完成 t8，取消未发出的面试问候 |

A 从事件 84 后接续，最终只新增 m43、m44 两条。即使 B 重复推送 m43，仍然只有四条。这里只需一个模拟模型，它可以返回固定内容，测试应断言传入消息的内容和顺序。真实第三方平台的原生聊天窗口不会自动回填此前的私聊全文。

## 四、顺序和故障

- 同一窗口内相邻短句可合并，建议首期关闭聚合便于验证。生成开始后新消息立即入库，进入下一轮。回复带 reply_to 指向对应输入，按实际提交顺序显示。下一轮装配时按轮次关联已完成回答，再放本轮新输入，每条只出现一次。
- 工作任务用条件更新领取，携带租约版本。进程恢复时，未调用外部服务的排队项可重领，已发出的模型请求核对用量并标中断，未确认写操作置 unknown。旧租约不能提交迟到结果。等待审批时释放执行资源，恢复前检查新消息是否改变了操作意图。
- 完成事务同时提交助手终稿、完成事件、需要的投递任务和合格的记忆候选。只给外部渠道投递一次，APP 走同步。发送成功与收到平台确认分开记录。确认丢失先查平台回执，无从查询时保留 unknown，避免重复发送。
- 取消与完成竞争时先成功提交终态者生效。部分字流不进入历史上下文。显式重新生成在原轮次内开启新尝试并关联旧版本，旧回复保留可查，已执行的写操作不得因重生成再次执行。
- 删除消息需传播删除事件、清理本地缓存并使相应摘要失效。已提交到 Ombre 的内容单独列出，需有可核实的关联与删除回执；不支持联动时明确显示待人工处理。旧备份遵循独立保留期。

## Lune 首批服务端接口 · v8 与 v9

[网关内嵌实验](experiments/ccr.md)下，以下所有路径及原对话接口统一加前缀 `/api/companion`。独立模拟服务没有此前缀。沿用 Bearer 设备凭证。生活、日记、日报只向唯一指定的主人设备开放。未认证返回 401，其他已绑定设备返回 403。缺少 life_binding 时不安装生活接口或启动时钟。

| 请求 | 返回 |
|---|---|
| GET /v1/life/settings | revision、settings、timezone、dry_run 和下次检查时间 mood_due、keepalive_due，时间均为 Unix 秒或 null |
| PUT /v1/life/settings | 提交 revision 和整份 settings，未填写的字段用默认值。过期版本 409，参数或组合错误 422 |
| GET /v1/life/mood | 当前即时值、底色、情绪、驱动力、挂心事项和单独的 notes。没有信号时 current 为 null |
| GET /v1/life/checks?limit=40 | 倒序检查记录和 has_more，后续传 before 等于上一页最后一个 id。最多 100 项 |
| GET /v1/usage/latest?low=30000&high=34000 | 当前所选最新回复的最后一次推理。low、high 均可省略，必须成对，边界包含在常用范围内 |
| GET /v1/diary?limit=20&offset=0 | 仅内嵌实验。可按 tag 或 q 过滤，列表省略正文，返回 entries 和 total |
| GET /v1/diary/{slug} | 仅内嵌实验。原日记详情。网关关闭日记时返回 404 |
| GET /v1/usage/daily?days=14&day_start_hour=5 | 仅内嵌实验。v10 合并原归档与共享聊天回执，source 为 gateway_archive+companion。命中率沿用原接口百分数 |

### 设置示例

首次启动后先 GET 再 PUT。以下为从 revision 0 开启离线演练的完整示例。编辑时保留原有字段。paused 暂停两个时钟，手动聊天仍正常更新。关闭 mood_enabled 会清除临时心情信号，重新启用时只处理新提交的对话。

```json
{"revision":0,"settings":{"mood_enabled":true,"show_notes":true,"note_threshold":0.25,"wake_enabled":true,"drive_threshold":0.7,"check_minutes":30,"gap_minutes":120,"daily_cap":4,"keepalive_enabled":true,"min_minutes":30,"max_minutes":90,"after_chat_minutes":30,"quiet_start":60,"quiet_end":480,"paused":false}}
```

跨端收到完成、换版或删除事件后重新读取状态，按 message_id 关联气泡，版本不匹配则刷新。notes 只在当前读取结果中显示，不追加到聊天、摘要或记忆。心情设置 revision 仅用于比较配置，不能用作聊天游标。

### 最新推理示例

```json
{"latest":{"message_id":"m2","turn_id":"t1","version":1,"attempt_id":"a1","model":"demo","upstream":"lab","input":32768,"uncached_input":3072,"cache_read":28672,"cache_write":1024,"cache_ratio":0.875,"output":36,"window_limit":131072,"context_ratio":0.25,"range_status":"normal","first_delta_ms":600,"elapsed_ms":1200.0,"input_tok_s":null,"output_tok_s":30.0,"unit":"CNY","amount_micros":300}}
```

v9 的 answer_metrics 按轮次及版本关联终稿回执。没有可核对的回执时返回 `{"latest":null}`，包括原固定回复和旧库未映射的版本。input 包含未缓存输入、缓存读和缓存写。cache_ratio 和 context_ratio 是比例，后者按本次配置的 window_limit 计算。零输入时 cache_ratio 为空。仅指定范围时返回 range_status，值为 low、normal、high。分笔重试只取末笔成功用量与金额，完整费用见 activity。elapsed_ms 从发起末次网关请求计到收到回执，包含该请求内部重试。output_tok_s 用该次输出量除以秒数。没有可靠输入测速时显示空值，不用首字时间推算。

## 文字兼容入口与合并日报 · v10

网关内嵌实验可选择为旧客户端开通聊天专用凭证。以下兼容路径位于网关根目录，不加 /api/companion 前缀。GET /v1/models 对专用凭证只返回 cynthia。POST /v1/chat/completions 用 Bearer，POST /v1/messages 可用 x-api-key。只发一种认证头。示例中的凭证为占位符。

```http
POST /v1/chat/completions HTTP/1.1
Authorization: Bearer <chat_token>
Content-Type: application/json
Idempotency-Key: phone-2026-0001

{"model":"cynthia","messages":[{"role":"user","content":"下午去面试"}],"stream":false}
```

- 仅写入最后一条 user 文字，支持字符串和 text 分块。整包最多 512 KiB，末条最多 16384 字符。客户端人设和旧历史不作为模型上下文。客户端工具调用、多媒体、已识别的后台请求返回 422。服务端绑定来源，忽略 X-Channel。
- 每条新消息用新 Idempotency-Key，重试沿用原值。同来源同键但内容不同返回 409。未提供键时根据非 system 历史的角色和文字计算指纹。完全相同的请求会取回已有答案，即使本意是再说一次。重试期间改变历史也可能生成新一轮。不要为所有消息设置同一个固定键。
- 成功返回 X-Companion-Turn 和该轮选中版本的最终用量。stream 为 true 时等终稿提交后一次性返回 SSE 事件，未实现逐字推送。断开连接不撤销已入队的任务。等待 70 秒超时返回 504，使用相同键重试。主动改答使用原生 regenerate 接口，会产生新调用。切回已有版本只读回对应的用量。
- GET /api/companion/v1/usage/daily 仅向主人开放。默认最近 14 个统计日，北京时间 05:00 开始。新调用按登记时间归日。旧归档每条助手记录计一笔，新账本按已结算的实际调用计数，包含失败重试、工具续调、改答，删除聊天不会抹去费用。分笔结算只累计子项。日报 input 指未命中缓存的输入，最新一轮的 input 则包含缓存读写。
- 保留原日报的 daily、today、hourly_today 和 credits。下方仅列扩展字段，summary_usage 另含新摘要池的完整日报。pending 按未结算的请求数计，暂不计入金额。companion_amount_micros 只含查询期内新账本金额，按各自单位的一百万分之一计，不能再加到日报总额上。

```json
{"source":"gateway_archive+companion","pending":{"chat":0,"summary":1,"mood":0},"companion_amount_micros":{"chat":{"CNY":900,"credits":0},"summary":{"CNY":0,"credits":0},"mood":{"CNY":7,"credits":0}}}
```

## 服务端心情模型 · v11

以下主人接口在网关内嵌时统一加 /api/companion。先 GET /v1/life/models 获取服务器允许的模型引用和聊天模型引用。聊天模型也需要单独获得心情用途授权。两个引用相同才代表共用同一模型配置。示例中的模型名仅用于测试。

```json
{"models":["economy","demo"],"chat_model":"demo"}
```

GET /v1/life/settings 后，保留原配置和 revision，修改 settings.mood_enabled 与 settings.mood_model 后整份 PUT 回去。以下为初始版本选择经济模型并开启静默唤醒演练的示例，其他字段取默认值。

```json
{"revision":0,"settings":{"mood_enabled":true,"mood_model":"economy","wake_enabled":true}}
```

- mood_model 为 null 时使用原离线规则。选择 demo 可按上面的测试清单改用主模型。开启时指定未授权模型返回 422。mood_calls_enabled 表示心情已启用且已选择可用模型。dry_run 只描述主动检查，不免除推理费用。
- GET /v1/life/mood 的 latest.status 可为 offline_rules、queued、running、applied、skipped、failed 或 interrupted。queued 与 running 时聊天已完成，稍后重新读取。current 是随时间衰减的状态，latest 是最近一次接触时的状态。大幅变化按 note_threshold 产生 notes，关联原气泡的 message_id。space_until 表示暂不建议打扰的截止时间，单位为 Unix 秒。
- GET /v1/life/mood/history?limit=40 倒序返回 items，最多 200 项。每项含 message_id、at、status、model_ref、label、instant 和 worry。关闭心情会清空这些记录，保留实际账单。改答不会重复分析，删除整轮会移除该轮记录并按保留的变化重新计算，无需重跑模型。
- Lune 日报新增 mood_usage、pending.mood 和 companion_amount_micros.mood。后台调用不进入聊天命中率和最新一轮用量。单次用量可在原轮次 activity 的 usage 中按 purpose 为 mood 查看。

### 模型输出样例

```json
{"pleasure":-0.3,"arousal":0.25,"dominance":-0.1,"emotions":{"担心":0.45},"drives":{"care":0.55},"worry":"身体状况","space":"keep"}
```

前三项为本轮增量，范围为正负 0.5。情绪和驱动力字典的每项增量在正负 0.6 内。牵挂仅支持预定义类别、keep 或 clear。space 可选 keep、request、release，分别表示保持、暂缓和解除。模型没有外发、改设置或调用工具的权限。

## 自主联系与渠道选择 · v12

主人凭证 GET /v1/life/channels 可读取网关已绑定的私聊渠道、当前可用渠道、已安装的只读来源和决策模型。内嵌时所有路径带 /api/companion 前缀。以下为模拟配置。

```json
{"dry_run":true,"bound":["cynthia","qq","wechat","telegram"],"available":["cynthia","wechat","telegram"],"sources":["diary","calendar","todo","memory"],"models":["economy","demo"]}
```

先 GET /v1/life/settings，保留原设置和 revision，按需要合并以下示例后整份 PUT。keepalive_enabled 和 wake_enabled 可独立启用，后者需要同时开启心情。outreach.channels 为空时停用渠道判断。

```json
{"revision":0,"settings":{"keepalive_enabled":true,"daily_cap":2,"gap_minutes":180,"outreach":{"channels":["cynthia","telegram","wechat","qq"],"private_channels":["cynthia"],"sources":["diary","calendar","todo","memory"],"model":"economy","model_daily_cap":6}}}
```

channels 的顺序为偏好顺序。可选范围取已绑定、已启用、当前可用三个集合的交集。私密场景再取与 private_channels 的交集。不能从客户端提交任意账号、收件地址或新模型。model 可与主模型相同，网关须单独开放 outreach 用途。model_daily_cap 按北京时间自然日限制本用途的模型请求，默认 6 次，包括失败和等待。daily_cap 限制建议联系次数，默认 4 次。dry_run 限制外发，模型请求仍须计费。

GET /v1/life/checks 中 outcome 和 reason 记录时钟是否发起检查。action 为 reviewing、wait、contact 或 null。decision_reason 说明最终选择，channel 只在建议联系时有值。以下为一项的部分字段。

```json
{"kind":"keepalive","outcome":"proposed","reason":"review_tasks","action":"contact","channel":"wechat","decision_reason":"model_timing","signals":{"calendar":"clear","todo":"due"}}
```

model_wait 表示模型决定暂不联系。channel_rejected 表示选择超出允许范围，conversation_changed 表示判断期间有新消息或会话变化。检查关联的 attempt_id 可用于核对账单。主人日报单列 outreach_usage、pending.outreach 和 companion_amount_micros.outreach，聊天最新用量不受影响。

## 私有草稿和一次性回看 · v13

继续使用主人凭证及 /v1/life/settings。GET /v1/life/channels 新增 draft_models。将下例合并到完整设置的 outreach 字段，再连同原 revision 提交。以下模型名为示例。两个时钟至少开启其一才能触发决策。

```json
{"channels":["cynthia","telegram"],"private_channels":["cynthia"],"sources":["calendar","todo"],"model":"economy","planning":true,"draft_model":"demo"}
```

- planning 默认 false。设为 true 后，决策模型在决定等待时可指定下一次复查的时间和事项。例如 `{"channel":null,"plan":{"task":"calendar","after_minutes":45}}`。允许的 task 为 review 或已授权的 diary、calendar、todo、memory。只能在 15 至 1440 分钟内安排一次，不得递归创建计划。计划只会唤醒一次新的判断，不能预约外发。
- draft_model 默认 null，维持原来仅选择渠道的行为。显式选择后，决策通过才调用该模型一次。它会收到人设、最近一轮有效问答各末尾至多 800 字、时间、渠道、心情及只读信号。不开启工具，不额外检索记忆。模型可通过 [PASS] 放弃。失败、疑似凭证、重复上一句、无效输出或超过 500 字均不保存正文。
- GET /v1/life/initiative 返回 dry_run、drafts 和 plans。仅主人可读，响应禁止缓存。正文不进入公共聊天、SSE、检查记录或记忆。草稿最长展示 24 小时。新消息、编辑、删除、暂停记忆和修改生活设置均会清空现有草稿，作废还在等待的计划。
- DELETE /v1/life/plans/{id} 取消未执行或正在评估的计划。首次取消返回 `{"cancelled":true}`，没有可取消项时返回 false。已发出推理的回执仍会对账。静默时段、暂停、会话变化和到期超过五分钟均不会补发。
- 日报新增 draft_usage、pending.draft、companion_amount_micros.draft。草稿是独立调用。owner 检查中的 attempt_id 仍属于渠道决策，草稿的 attempt_id 属于正文调用。二者均不会覆盖最新聊天用量。

计划记录示例

```json
{"dry_run":true,"drafts":[],"plans":[{"id":12,"task":"calendar","due":1781327700,"state":"pending","reason":null,"result_id":null}]}
```

due 使用 Unix 秒。可查看最近 40 条计划。状态有 pending、claimed、completed、cancelled、expired 和 skipped。result_id 对应后续检查记录，completed 表示已完成复查。

## Lune 0.3 · 消息操作与附件

- POST /v1/messages 的扩展字段均可省略。示例 `{"client_message_id":"doc-1","content":"看看这个","attachment":{"name":"a.txt","mime":"text/plain","data":"SGVsbG8="}}`。每轮一份 JPEG（最多 128 KiB，长边最多 1600 像素）或 UTF-8 纯文本（最多 24 KiB），data 为标准 Base64。附件保存在 Core 数据库内，消息列表和事件只返回名称与类型。绑定设备按需 GET /v1/turns/{turn_id}/attachment。整轮删除时同时删除附件。原附件仅参与本轮及改答，不单独传入记忆或历史摘要，模型的回复本身仍可能提及文件内容。
- 可用 reply_to 指定引用消息 ID，当前轮引用节选最多 2048 字。编辑重发提供新 client_message_id 及 `"replace":{"turn_id":"原轮次编号","version":1}`。只允许替换最新且未在生成的轮次。旧问答和所有旧版本在新消息入队的同一事务删除。新推理失败不会恢复原文本。已完成的写入及计费不撤销。冲突返回 409，重复提交同一请求返回同一编号。
- POST /v1/messages/search 示例 `{"q":"面试","before_seq":120}`。按消息序号倒序，before_seq 可省，返回 messages 和 has_more，每页 30 条。只搜索可见消息正文。
- 公开摘要为可选 thinking_summary 字段。内部网关仅转发供应商明确提供的公开摘要（例如 OpenAI 兼容增量 reasoning_summary），最多 2048 字。Core 将它与最终回复版本绑定，切换版本恢复对应摘要，整轮删除同时清除。缺少摘要就不显示星标。没有从原始思维链或聊天滚动摘要提取文字。

## Lune 0.4 · 主人设备与后台额度

只有 life_binding 对应的设备能读取下列接口。主设备以外的绑定返回 403，所有这些响应禁止缓存。无主人绑定时不挂载。配置主人绑定后，PUT /v1/memory 和 POST /v1/turns/{id}/memory/skip 同样限主人。

| 方法与路径 | 用途 |
|---|---|
| GET /v1/controls | 当前 revision、settings、按币种的 usage、后台费用上限 routes、最近阻止原因 blocked |
| PUT /v1/controls | 交回 revision 和完整 settings。并发冲突为 409，拒绝未配置的工具，提交成功后版本加一 |
| GET /v1/controls/tools | 网关白名单与实际可用性，包含名称、风险、主人开关及审批资格。只会缩减权限 |
| GET /v1/controls/cache | 最多 30 条可见已选回复的最终推理统计，按消息倒序，剔除历史版本、已删除轮次、辅助任务和工具中间调用 |
| GET /v1/controls/recall | 最近一次成功回复实际采用的 Ombre 文本节选和轮次 ID，最多 4096 字。只驻留在 Core 进程内，不写 SQLite，不重新调用 Ombre。无记录时返回空对象 |

合成示例，单位为该币种的百万分之一。更新时保留读取到的其余设置，省略的字段会恢复默认值。

```json
{
  "revision": 0,
  "settings": {
    "enabled": true,
    "economy": true,
    "balance_guard": false,
    "CNY": {"day": 2000000, "month": 40000000, "summary": 1200000, "mood": 400000, "outreach": 300000, "draft": 300000},
    "credits": {"day": 0, "month": 0, "summary": 0, "mood": 0, "outreach": 0, "draft": 0},
    "disabled_tools": []
  }
}
```

日、月按北京时间零点切分，与缓存日报默认凌晨五点不同。四个用途字段是各自的每日限额。开启预算时 0 代表暂停。计入当期已结算和当期仍未决的预留，历史未决按原发起周期占用，held 包括所有未决预留。拒绝原因包括 limit、unknown_price、unverified 和 balance。预算只涵盖经过 Core 的这四类后台推理，前台对话和网关其他任务单独计账。

服务端通过 Services.background_costs 显式注入元组。每个 Ceiling 为某个用途和模型指定最坏情况下单次调度总费用，需包含重试和轮询池的所有分次费用。例如 `Ceiling(purpose="mood", model="economy", unit="CNY", amount=8000, sites=("lab",))`。只允许已配置模型。启用后无报价则跳过，未决账单无预留、当月结算超过配置上限或单位不符会阻止继续调用。上游实际收费与报价不一致时，无法追回已经发生的费用。未启用时保留原有隔离实验行为。

同一 SQLite 写事务检查限额、选模型、记录待结算项和预留。结算复用 usage 的幂等账本。经济模式仅在原模型无法使用时选择该用途同一币种内更便宜的已配置模型。摘要固定使用原有池。可选 balance_guard 由 Services.balance_ok 读取网关内存中的余额监控信号，所有绑定站点须有两小时以内且未低于提醒线的记录，缺失时不发起。此入口不主动联网查余额，也不调用告警服务。

工具开关只作用于已授权的聊天工具。展示和调用前都校验权限，已发出的动作不保证撤销。当前受限于天气、日历两个只读适配器和独立沙箱笔记审批。笔记使用原有 approval 接口，逐次授权，超时拒绝。没有新增任意写工具和外发权限。

## Lune 0.5 · 主动来信与单人私聊

v16 迁移只建空队列，不给旧配置增加发送许可。以下均使用临时数据库。可运行 `python -B -m unittest tests.test_telegram tests.test_outreach`，只用模拟传输。

1. 在服务端设置唯一的主人绑定和渠道，向 `create_app` 或 `mount_companion` 显式传入 `enable_ccr_delivery=True` 才能启用 Lune 投递能力。接入 Telegram 需另传 `telegram=Telegram(token, owner_id, transport=...)`，并在 outreach 中绑定单独设备。测试必须注入 `httpx.MockTransport`，省略 transport 会访问 Telegram。服务端单独保管令牌。直接注入机器人便会轮询和回复普通私聊，无需允许主动联系。只支持独占长轮询，不能与 webhook 或另一个消费者同时使用。
2. 主人读取 `GET /v1/life/channels`。例如 `{"delivery":["cynthia"],"available":["cynthia","telegram"],"dry_run":true}`，省略其余字段。delivery 表示服务器已配置的发送渠道，available 是当前可考虑的渠道。手机不能指定收件人。
3. 先读取 `GET /v1/life/settings`，按需更新整份 settings 并带原 revision 提交。下例仅为其中的 outreach 字段。需另启用唤醒或定时检查。模型、信号和渠道须已绑定。

```json
{"channels":["cynthia","telegram"],"deliver":["cynthia"],"private_channels":["cynthia"],"sources":["todo"],"model":"economy","draft_model":"demo"}
```

deliver 必须同时属于 channels 和服务端 delivery，需要草稿模型，默认空列表。dry_run 只表示所有主动发送都关闭。上例若模型选中 Telegram，仅生成私有草稿，绝不改发 Lune。关闭许可或改变收件人会阻止未发出的旧任务。无法撤回平台已经受理的消息。

- 主动来信通过 `message.created` 和普通快照同步，来源为 `initiative:cynthia` 或 `initiative:telegram`。该轮只有一条 assistant，input_ids 为空，可以引用和删除，不能重新生成。服务端把这段话带给下一次集成模型请求，不触发新的心情分析、记忆导出或聊天计费。生成成本沿用 draft 账本。最新聊天用量保持指向最近一轮普通回复。
- `GET /v1/life/alerts` 仅主人可读。返回 `{"latest":{"id":"sample","seq":42}}` 或 `{"latest":null}`。只查最后一次用户输入之后、未删除的 Lune 主动消息。设备自行按序号去重。Telegram 的消息不会再次触发 Lune 后台提醒。
- `GET /v1/life/checks` 增加 delivery 和 attempts。未投递为 null。queued 等待、sending 正在发送、sent 已写入 Lune 或平台确认、skipped 已取消、failed 明确失败、unknown 待核对。sent 不代表对方已读。只将未进入投递流程的草稿返回给 `GET /v1/life/initiative`。
- Telegram 仅处理一小时以内、绑定本人发送到私聊的普通文字，忽略群组、其他账号、命令和媒体。入站游标与消息同事务写入。`telegram:` 为保留的客户端消息编号前缀。只为首次完成的入站回复排队。超过 4096 字的回复发节选，原文留在共享会话。
- 主动投递有效期五分钟，普通待发回复一小时。每次发送前重新检查目的地和有效性。仅对明确的 429 和 1 到 300 秒内的 retry_after 重试，最多三次尝试。超时、回执不匹配和重启时处于发送中的任务记为 unknown，不自动重发。只有确认的 Telegram 主动消息才同步进共享聊天。

## Lune 0.7 · 私聊、提醒和健康

路径相对于挂载点 `/api/companion`。以下请求均使用主人设备的 Bearer 凭证。其他已绑定设备返回 403。响应禁止缓存。

- `GET /v1/life/alerts?after=41&wait=18` 最多等待 18 秒。wait 允许 0 到 20 的整数秒。正数只返回超过 after 的最新有效 Lune 来信，例如 `{"latest":{"id":"sample","seq":42},"wait_supported":true}`。超时返回 `{"latest":null,"wait_supported":true}`。省略 wait 或设为 0 仍按旧版直接读最新一条，客户端自行比较序号。返回值不含正文。
- `GET /v1/life/health/huawei` 仅在服务端装载采集器时注册。示例为 `{"as_of":"2026-12-30T12:00:00+08:00","steps":6248,"sleep_minutes":452,"bpm":72,"oxygen":98.0}`。云端步数从北京时间零点开始，其他三项为近 24 小时的睡眠分钟数、平均心率和最新血氧百分数。缺失值为 null。样本只计完整落在时间窗内的区间，重叠步数不合计。采集失败或分页未完成返回 502。令牌和采集器由服务端配置，不接受客户端传入地址。不会自动写入消息或记忆。
- `GET /v1/life/channels` 的 bound 表示绑定，available 表示当前可供主动决策使用，delivery 表示服务端允许配置主动投递的范围。实际发送还需主人开启并通过发送前复查。QQ 与微信的被动回复不需要主动权限。
- 数据库 v17 迁移保留原投递记录，按渠道、绑定目标、平台消息号去重。仅接受绑定私聊文本。平台确认后的主动消息来源新增 `initiative:qq` 和 `initiative:wechat`，与其他渠道共享历史，不再触发 Lune 来信提醒。聊天原文可能包含手写标签，其他平台的文字客户端会收到原文。
