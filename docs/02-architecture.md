# 02 · Lune 与 Cynthia Gateway 的架构

[项目首页](../README.md) · [手机体验](01-product.md) · [接口](03-data-api.md) · [验收记录](07-roadmap.md)

**一位主人，一条连续的私人对话。** 早上在 Lune 聊面试，下午在已绑定的 Telegram 私聊说“结束啦”，服务端可以接上上午的话。重新打开手机应用时能补齐这一轮。QQ 和微信不会因此收到这段聊天的副本。

## 东京试用升级路径

`Lune → /api/companion/v1 → Core → 同机原网关 /v1/messages → 上游`。原网关保留自己的入口、缓存位置、摘要池、归档和记忆任务。Core 维护设备会话、历史版本、流式展示和本地提问卡片。转发进程没有上游密钥或 Ombre 客户端，禁止失败回退到直连。手机地址不变。具体部署和限制见[升级单](../deploy/systemd/RELAY.md)。

原网关按收到的对话开头定位摘要，Core 发送按执行顺序排列的有效完成轮次，排除已删和禁止记忆的记录。保留 BP2 位置，不套用 Core 的 12 轮节选策略。超出 4096 轮或历史正文 4 MiB 会报 context_overflow，不静默换窗。Lune 和 Orange Chat 共享网关行为，彼此的客户端本地时间线依然独立。普通网关转发不接管 Orange Chat 的外部工具。

## 当前架构

下图为同进程内嵌方案，东京试用采用上面的转发路径。

**Android 0.9.4 · 服务端 0.9.1**。Lune 负责手机交互。Cynthia Gateway 是统一服务入口，启动时在同一 Python 进程内挂载 Core。Core 维护共享对话和主动状态，Ombre Brain 独立运行，提供长期记忆。代码分仓便于分别维护，内嵌模式只需一个网关进程。

下图表示已在隔离环境验证的组合方式。虚线表示按配置启用的能力。真实平台收发和正式服务器切换尚未验收。

```mermaid
flowchart TB
    Phone["Lune · Android"] <-->|HTTPS / SSE| API
    Chat["Telegram · QQ · 微信私聊"] <-.-> Bots
    subgraph Host["Cynthia Gateway · 同一进程"]
        API["/api/companion/v1"]
        Bots["私聊适配器"]
        API <--> Core
        Bots <--> Core
        Core["Core · 统一对话与调度"]
        Core <--> State["core.db · 聊天与活动"]
        Core --> Engine["内部推理与工具接口"]
        Engine --> Ledger["inference.db · 调用账本"]
        Core -->|查询| Archive["原网关日记与归档"]
    end
    Engine --> Providers["聊天模型与摘要池"]
    Engine -.-> Tools["授权的 MCP 工具"]
    Core -->|按需召回| Brain["Ombre Brain · 独立服务"]
    classDef focus fill:#efe2ea,stroke:#936985,color:#302431
    class Core,Phone focus
```

- **统一入口**　Lune 填写网关地址和 `/api/companion` 前缀，应用追加 `/v1`。平台适配器用各自的身份校验和绑定规则接收私聊，交给同一个 Core 处理。平台账号不用持有主人手机凭证。
- **统一上下文**　服务端按顺序保存消息、已选回复版本和活动。一轮模型输入由人设、滚动摘要、选取的近期问答和按需召回的资料组成。模型上下文的长度与聊天历史保存量相互独立。
- **独立权限**　手机可以查看主人专属的生活记录、预算和配置。外部入口只接收针对本渠道的回复。共享上下文意味着回复可能提到其他渠道的私人信息，只绑定本人控制的私聊。
- **独立存储**　同进程内的 Core 和内部推理服务分别使用 `core.db` 和 `inference.db`。原网关库继续维护自己的归档和日记。Ombre 通过受控接口访问，手机没有这些数据库的直接访问权。

## 每项决定由谁做

| 事项 | 负责方 | 使用方式 |
| --- | --- | --- |
| 头像、字体、心声标签、语音与健康权限 | Lune | 本机解析手写标签，单独展示公开思考摘要。健康摘要放入草稿后由主人决定是否发送 |
| 人设与消息顺序 | 服务端配置与 Core | 启动时读取人设文件。Core 处理去重、排队、回复版本、取消和事件补拉 |
| 心情、驱动力、计划与主动联系 | Core | 一个服务端状态供所有入口共用。手机展示变化，后台模型可以建议等待或选择一个渠道 |
| 模型和费用 | Core 与网关 | Core 按任务选择允许的模型、检查预算。网关路由上游、复用摘要池并记录调用，Core 将回执关联到回复版本 |
| 工具 | Core 与网关 | Core 编排当前轮次。网关执行已授权的工具，内嵌启动器接入受限 MCP 读取。模拟写入审批单独验证 |
| 长期记忆 | Ombre Brain | Core 可召回资料。当前内嵌启动配置关闭新对话的自动记忆投递 |
| 日记、用量和缓存 | 原网关与 Core | 日记只读原服务，日报合并旧归档与新调用。聊天页只显示最新一轮匹配的用量，缓存监控另看历史 |

## 一条消息怎样完成

```mermaid
sequenceDiagram
    participant L as Lune
    participant C as 网关内的 Core
    participant O as Ombre
    participant G as 网关内部推理
    L->>C: 提交消息与客户端消息编号
    C->>C: 去重、写入原文和待执行轮次
    C-->>L: 接收回执与消息序号
    opt 允许召回
        C->>O: 查询相关记忆
        O-->>C: 返回资料
    end
    C->>G: 发起聊天推理
    opt 请求授权工具
        G-->>C: 工具请求与本次用量
        C->>G: 校验授权并调用工具
        G-->>C: 工具结果
        C->>G: 带结果继续推理
    end
    G-->>C: 最终文本与调用回执
    C->>C: 保存选中回复和对应的用量
    C-->>L: 通过事件流同步，断线后可补拉
```

一次对话可以包含多次调用。工具中间结果和后台提示不作为新的用户消息写入。普通文本可流式返回，工具路径等终稿确定后再展示。手机退出不等于取消生成，重新连接时依据服务端快照和事件恢复。详细规则见[客户端协议](03-data-api.md)。

## 主动联系与后台成本

心情唤醒依据驱动力阈值，主动存续按间隔检查，两项默认关闭。Core 先检查暂停、安静时段、最近聊天、当前前台任务和额度，再按授权读取信号。模型可以选 Lune、Telegram、QQ、微信中的一个可用目的地，也可以等待。渠道判断使用受限信号，生成草稿使用单独的模型配置。

**允许考虑一个渠道和允许实际发送是两项设置。** 还需服务端开通对应投递能力。默认不外发，条件不足时等待或保留供主人查看的草稿。后台任务可与聊天复用模型，也可以选便宜的模型。每项任务的预算、回看和投递状态见[自主生活与预算](05-life.md)。

## 与旧路径的关系

| 运行方式 | 适用范围 |
| --- | --- |
| Gateway 挂载 Core | 当前集成方向。单进程、单 worker，共用生命周期，网关重启也会影响 Core。候选部署见 [systemd 手册](../deploy/systemd/README.md) |
| `python -m cynthia` | 本机独立模拟服务，固定回复，用于测试客户端协议。早期的独立 Core 容器保留为设计参考，内嵌部署无需另开此容器 |
| Orange Chat 与普通网关凭证 | 继续使用原有网关路径。已有聊天不会自动迁入 Core。只有单独配置文字兼容凭证的请求才能加入共享对话，旧客户端不会自动补齐跨端历史 |

网关内部通过 ASGI 调用推理与工具服务，避开普通聊天代理的二次上下文处理和归档。当前启动器指定 `export_delay=None`，因此可读取 Ombre 记忆，**新对话不会自动写回 Ombre**。带回执的记忆投递已在独立实验中验证，启用前仍须核对权限、记忆提取和去重。召回也可能更新记忆活跃度，隔离实验应使用副本。

## 从源码核对

| 要核对的问题 | 实现 |
| --- | --- |
| 服务如何启动和挂载 | [systemd 入口](../gateway_lab/systemd_entry.py) → [组装服务](../gateway_lab/launch.py) → [挂载与日记、日报](../gateway_lab/embedded.py) |
| 一条消息如何执行 | [设备 API](../cynthia/api.py) → [对话运行时](../cynthia/runtime.py) → [上下文与推理](../cynthia/integration.py) |
| 模型如何选择联系渠道 | [主动联系](../cynthia/outreach.py) · [渠道配置与验证](05-life.md) |
| 手机怎样同步并呈现消息 | [连接与协议](../android/app/src/main/java/app/ccr/mobile/Gateway.kt) · [会话状态](../android/app/src/main/java/app/ccr/mobile/CompanionState.kt) · [安卓说明](../android/README.md) |

## 源码依据与取舍

以下是早期设计参考。版本号用于追溯取舍，当前运行路径以上文和对应源码为准。

| 参考实现 | 采用的思路 | 需要改变的地方 |
|---|---|---|
| wang-guan-open @ 8ba06d7，context.py、scheduled.py、background_tasks.py | 分块上下文、未完事项、分任务选模型 | 公开版未注册主动循环，微信近期记录分开，批量压缩后删原文。Core 统一私聊并保留原文 |
| anteros @ 8bb3064，src/proactive、src/gateway | 事件唤醒、静默、过期与投递结果不明 | 唤醒可以不联系。群聊内容不进入私人库 |
| orange-chat-latest @ 5af85ba，MoodDrives.kt | 想念、分享欲、牵挂、闲四种驱力 | 数值由服务端统一维护，手机不再触发第二套主动消息 |
| cynthia @ 487e336，src/stores/chatStore.ts | 流式交互、工具状态 | 新端不再自行拼人设、摘要和工具循环 |
| cynthia-gataway @ 436af11，gateway/pipeline、gateway/services | 路由、BP2 经验、工具权限和费用 | 共享对话走内部推理，普通网关调用保留旧路径 |
| cynthia-omber-brain @ 9668bdf，app/server.py、app/dreamer.py | 记忆提取、延续同主题事件、反思 | 不再复制一套长期记忆服务，检索副作用单独处理 |

仅参考设计。引用第三方实现、素材或分发应用之前逐项复核授权。
