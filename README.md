# Cynthia Core

**Lune · 网关内嵌后端与静默演练**　个人使用，单一角色，所有已绑定的私聊入口共享一条连续对话。已实现双设备文字对话、SQLite 恢复和事件补拉。常规测试使用模拟身份和固定回复。已在隔离副本验证本地 Qwen3、网关与 Ombre 记忆召回。未连接正式服务或个人数据。

希望做到的一件小事是，早上在手机里说“下午去面试”，下午在 Telegram 只发一句“结束啦”，他能接上上午的话。晚上回到手机，两端消息都在原来的位置。如果他本来打算晚点问面试结果，这个计划也会随新消息调整。

## Lune 后端实验

Lune 手机端（原代号 CCR）、Telegram、QQ 和微信可通过同一网关入口共享对话，跨平台收发当前只在模拟环境验证。Core 可作为网关内部模块运行。已在临时副本验证同进程装载、心情读取、静默唤醒、最新用量、网关日记和日报。心情可选择离线规则或单独的模型。已用模拟上游验证模型切换、情绪累积与衰减。唤醒时可由独立模型选择一个可用私聊渠道或等待。可选生成仅主人可见的草稿，或安排一次稍后回看，默认不外发。0.5 新增可选的手机主动来信和单人 Telegram 私聊，未接正式平台。见[自主联系](docs/05-life.md)。使用专用凭证的文字客户端可通过两种兼容协议加入共享对话。Lune 日报合并原网关归档与新调用。普通网关凭证仍走原接口。见[联调边界](docs/experiments/ccr.md)、[接口示例](docs/03-data-api.md)和[验收](docs/07-roadmap.md)。

## 服务端 0.8 · Linux systemd

[试运行、备份和回滚](deploy/systemd/README.md)适用于独立 Python 3.12 环境和原生网关进程。手机继续使用 Lune 0.7.1。演练使用临时回环服务、测试数据和固定回复。它会验证设备权限、Ombre 调用、对话、SSE、用量、提醒、备份恢复，然后自动退出。真实站点尚未部署。

## 沙箱复现

在仓库根目录使用 Linux 和 Python 3.12。依赖已安装时直接运行最后一行。测试自建临时数据库，网络测试只绑定本机回环地址和随机端口。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest discover -v
```

仅运行服务时只需 requirements.txt。下面在当前 shell 内生成两枚临时测试凭证，分别代表同一主人的手机和第二个私聊入口。不要使用真实网关或平台密钥。

```bash
export CYNTHIA_PHONE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CYNTHIA_SECOND_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m cynthia
```

仅监听 127.0.0.1:8765，按 Ctrl+C 退出。原型通过 Authorization 请求头的 Bearer 令牌识别设备。默认写入当前目录的 var/mock.sqlite3，同一路径只能运行一个实例。两枚令牌都可读取完整历史；更换令牌不会清空数据库。使用虚构数据，不对公网开放。

要看“面试”跨端接话，可以直接运行 `python -m unittest -v tests.test_api.ApiTests.test_t01_two_devices_share_context_and_history`。测试会验证第二次请求真正收到之前的问答。首字后断线测试为 `python -m unittest -v tests.test_live`。

### P3 天气与日历演示

运行 `python -m tests.tool_lab`。同一进程里有两个 ASGI 服务和两份临时 SQLite 库。Core 请求内部测试网关，后者依次执行合成天气预报和日历查询。规则模型在第三次推理给出终稿。演示不读真实日历，不连接外网。

```text
phone 明天在杭州有什么安排？出门需要带伞吗？
core 明天下午三点去看展，杭州有雨，记得带伞。
mcp.weather.forecast completed
mcp.calendar.list completed
2 条消息，3 次模拟推理，1 次模拟召回，1 次模拟记忆提交。
```

运行 `python -m unittest -v tests.test_internal tests.test_tool_loop` 验证权限、账本、断流和恢复。工具默认关闭。实验中每次生成最多执行两个只读工具，每一步最多一个。启用工具时等收到终稿后再显示文字，避免向设备显示中间步骤。普通纯文本路径仍支持实时分片。见[协议和限制](docs/04-integrations.md)与[验收记录](docs/07-roadmap.md)。

### P3 流式推理与模拟写入

运行 `python -m unittest -v tests.test_providers tests.test_approvals`。合成上游分别模拟 OpenAI Chat Completions 和 Anthropic Messages，覆盖分片参数、缓存用量与断流。工具参数只在完整结束帧和有效账单到达后才生效。纯文本另有真实回环端口的首字测试。

审批实验默认关闭。显式启用时，指定的模拟手机可查看并批准一条具体便签。目标固定为临时网关库内的 sandbox 笔记本。拒绝、超时、取消或审批凭证无效均不写入。真实 MCP 写操作未开放。查看[审批样例](docs/03-data-api.md)及[流式与计费限制](docs/04-integrations.md)。

### P3 网关隔离联测

运行 `python -m unittest -v tests.test_pool` 验证摘要池分笔记账和回执丢失恢复。另有[网关 MCP 授权与摘要池组合实验](docs/experiments/p3-guards.md)，仅在临时副本应用候选补丁，接入原网关的注册表、MCP 客户端和摘要选路代码。远端与费用均为模拟。需要可信的相邻检出副本和额外测试依赖。

### P2 离线演示

运行 `python -m tests.lab` 即可看两轮跨端问答，以及模拟推理、回执、记忆查询和投递的次数。演示通过 ASGI 和 HTTPX MockTransport 运行，使用临时数据库，不需要密钥、端口或相邻仓库。记忆投递等待缩短为零，模拟费用不代表真实报价。关闭演示即删除临时库。`python -m cynthia` 仍走 P1 固定回复，不加载 P2 测试服务。

用 `python -m unittest -v tests.test_integration` 复现断流、对账、撤回和其他组合场景。另有可选的[格式兼容检查](docs/07-roadmap.md)，会运行本地可信 Gateway 仓库的两个 Python 文件。默认测试不执行相邻仓库代码。

运行 `python -m unittest -v tests.test_versions tests.test_memory_controls tests.test_context` 可复现改答、切回旧版本、整轮删除、暂停记忆和一万轮合成历史的上下文检查。

- 最新一轮可重新生成，成功后在原位置更新。旧版本仍可切回。取消、失败或进程中断时保留上一次成功的答案。
- 删除整轮会清除本地问答及旧版本的正文。已发送或回执不明确的记忆需单独核对。测试版可从 `GET /v1/memory/review` 找到这些记录。
- P2 的记忆开关控制 Ombre 查询和投递。暂停期间聊天仍保存，模型仍接收上下文。暂停会跳过待发记忆，恢复后不会补投。

### 摘要模型对照实验

```bash
python -m tests.lab --summary demo
python -m tests.lab --summary economy
python -m unittest -v tests.test_summary
```

前两条命令各跑 15 轮合成对话。主聊天使用 demo，摘要分别使用 demo 和 economy。实验按用途、模型与单位分别列出模拟调用次数和金额。两种模拟模型使用相同的虚构单价，不能据此判断真实价格和摘要质量。常规启动和未指定模型的测试默认关闭额外摘要调用。

### 当前边界

- 实现了 [本地聊天、版本和记忆控制接口](docs/03-data-api.md)。已在临时库运行 Ombre 的 MCP 查询、记忆提交和手动反思。真实 Telegram、设备配对、真实模型与 MCP 工具、正式记忆服务、移动界面和后台生活待开发或联调。
- 单个 SQLite 文件代表一名主人和一条对话。每条输入单独发起一轮。默认模拟模型能接续“面试”样例，其他输入返回轮次提示。上下文默认使用最近至多 12 轮完整问答和更早的至多 8 轮节选。可在隔离测试中指定滚动摘要模型，摘要和聊天分开记账。超过窗口时优先保留人设和当前消息，历史按完整问答移出。离线默认按 UTF-8 字节估算输入，实际模型需要匹配的计数器。
- 服务端保留最近 1000 个事件。GET /v1/events 默认持续订阅，加 follow=false 只读到当前积压清空。游标过期返回 410；已建立连接的慢客户端收到 sync.reset 后应重新获取快照。临时分片不写库。
- P1 用操作系统文件锁、单写线程和 attempt_id 防止重复提交。退出时仍在生成的轮次下次启动标记 interrupted，尚未开始的输入继续排队。P2 测试可按尝试编号查账，断流后不重发推理。
- 额外的摘要和记忆请求会筛查部分凭证格式。主聊天仍会接收用户原文及近期历史。只用虚构内容测试。
- 本机 Starlette 1.6 的 TestClient 对 httpx 发出弃用提示。测试仍可运行，更新测试依赖时需验证兼容性。

## 先读什么

| 想知道什么 | 文档 |
|---|---|
| 打开手机会看到什么，什么值得保留 | [产品与交互](docs/01-product.md) |
| 谁负责聊天、工具、记忆和模型 | [架构与决策](docs/02-architecture.md) |
| 怎样让多端不断线、不重发、不错序 | [数据与客户端协议](docs/03-data-api.md) |
| 怎么接现有网关，保护缓存和记忆 | [服务接口与迁移边界](docs/04-integrations.md) |
| 他何时主动、如何选模型、怎么算钱 | [自主生活与预算](docs/05-life.md) |
| 如何隔离两台机器，怎样恢复 | [部署、备份与回退](docs/06-operations.md) |
| 下一步做什么，如何判断完成 | [路线与验收](docs/07-roadmap.md) |

## 已确定

- 独立开发 Core，保留现有 Cynthia Gateway、Ombre Brain 和 OrangeChat。旧聊天记录无需迁移。
- 人设约 3000 token，由服务端提供。手机、Telegram、QQ 等入口共用同一人格、记忆与私人消息序列。工具统一挂在 Gateway。
- 自主生活采用 B 档。可以有兴趣、计划和主动行动。活动记录对主人全部可查，现实活动须有实际依据。
- 后台模型可随时改用主聊天模型或单独的经济模型。手机只承担交互、同步和授权的原生能力。
- 4C8G 临时开发测试，2C2G 同机 Docker 为正式部署目标。个人数据留在小服务器。

**安卓前端**　[Lune 原生客户端 0.7.1](android/README.md) 支持本机演示与隔离 Core 的消息、附件、回复版本和主人管理功能。0.7 增加听写、轮流语音对话、健康摘要和可选常驻提醒。验收只用合成数据。Web 尚未开始。

**网关部署**　见[隔离环境试运行与备份](deploy/README.md)。QQ 私聊和微信 iLink 需要单独配置。尚未使用正式账号、生产镜像或个人数据库。

## 下一次集成验收

已在隔离环境验证跨端接话及一问一答中的三次模拟推理记账。已在网关临时副本验证只读 MCP 授权及摘要池故障切换。两种流式工具格式和计费已用合成响应验证。[Ombre 隔离验证与复现](docs/experiments/ombre.md)覆盖两个模拟设备、独立回执、重启恢复和长问答全文提取。长问答需配套的 Ombre 候选补丁和显式容量配置。后续需要核对具体中转站的兼容性、实际扣费与真实模型的提取质量。

本文档中其余技术选型、接口名、阈值与交互均为**建议方案**。变动时同时更新对应契约与验收项。真实人设、聊天、API Key、数据库、记忆文件和带个人数据的截图均不提交到 Git。
