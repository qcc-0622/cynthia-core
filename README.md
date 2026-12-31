# Lune · Cynthia Core

Lune 是一个个人使用的原生 Android 聊天客户端。Cynthia Core 在服务端维护一条连续的私人对话，可以嵌入 Cynthia Gateway。比如，早上在手机里说“下午去面试”，下午从另一个绑定的私聊入口发“结束啦”，同一个角色可以接着早上的话聊。回到手机，两边的消息都在这条对话里。

**Android 0.9.4** · **服务端 0.9.1** · [总架构图](docs/02-architecture.md#当前架构) · [多 Agent 协作](docs/08-collaboration.md) · [安卓使用与构建](android/README.md) · [服务端演练](deploy/systemd/README.md) · [验收记录](docs/07-roadmap.md)

![聊天、生活、设置之间滑动的实心胶囊](docs/preview/tabs.gif)

[观看或下载 12 秒交互演示](docs/preview/lune-0.8.2.mp4) · [查看心声和思考摘要的展开效果](docs/preview/notes.gif)

演示使用应用自带的离线数据。手机界面、临时 Core 和隔离网关已分别测试。Telegram、QQ、微信的跨端收发使用模拟传输，尚未接入正式账号、网关或个人记忆库。

## 从哪里开始

[东京 Agent 升级单](deploy/systemd/RELAY.md)将已安装的试用版切回原网关。手机地址和设备令牌不变。Core 经同机 `/v1/messages` 交给已有网关处理 BP2、摘要池、缓存、归档和 Ombre。原来的 [TRIAL](deploy/systemd/TRIAL.md) 会直接访问上游，只留作旧版参考。

| 目标 | 入口 |
| --- | --- |
| 在手机上试用 | 构建下方的 Preview 包，安装后直接进入离线演示，无需账号或模型密钥 |
| 运行两轮跨端对话 | 按下文安装 Python 依赖，然后在仓库根目录运行 `python -m tests.lab` |
| 验证手机与后端协议 | 在根目录运行 `python -B android/check_loopback.py`，需要 Android 构建环境和 Python 测试依赖 |
| 接入隔离网关 | 先读[网关联调](docs/experiments/ccr.md)和[设备协议](docs/03-data-api.md)，再看[连接操作](android/README.md#聊天和设置) |
| 准备部署、备份和回退 | [原生进程与 systemd](deploy/systemd/README.md) · [Docker 隔离演练](deploy/README.md) |

## 0.9 集成版

- 离线试用时，进入「设置 → 模拟提问卡片」，在底栏上方的卡片中点选、自己写答案，或点 × 跳过。
- 点「设置 → 模拟工具调用」，体验实时进度、回复上方的折叠记录与单次调用详情。在线读取详情需主人设备和 Core 0.9.1。
- 连接 0.9 服务后，双方名字与头像可以同步，选中文字可引用到具体片段。旧服务继续使用整条引用。详见[手机操作](android/README.md)与[增量协议](docs/api/companion-v1-0.9.md)。
- 网关语音转写需要另行配置，默认关闭。听写文本只进入草稿，语音通话仍使用系统识别。参考[转写配置](deploy/systemd/README.md#可选的网关转写)。
- 数据库升级到 v22，只能向前迁移。升级前先验证成对备份和恢复。旧客户端无法操作提问卡片，混用时可在工具管理中关闭 `core.ask_user`。

## 安卓前端

前端源码、资源、Gradle Wrapper 和测试都在 [android/](android/)。使用 JDK 17、Android SDK 37 和 Build Tools 36.0.0。配置 `JAVA_HOME` 和 `ANDROID_HOME` 后，在仓库根目录执行以下命令。首次构建需要下载 Gradle 和依赖。

```bash
cd android
./gradlew :app:assemblePreview
```

安装 `android/app/build/outputs/apk/preview/app-preview.apk`，最低支持 Android 8.0。预览版使用构建机器的调试证书，覆盖升级需要相同签名。签名文件不在仓库中。

- **聊天**　轻点气泡展开操作，再点收起。点右上角的心形展开自定义标签里的心声，点四角星展开网关返回的公开思考摘要。点最新一轮用量查看输入、输出和缓存命中。照片可以从气泡原位放大。
- **生活**　阅读网关日记，查看心情变化、活动足迹和计划。健康数据按需授权，放入草稿后由用户决定是否发送。
- **设置**　管理设备连接、模型、工具权限、后台预算、联系渠道、字体及主题。开启手机通知和允许服务端主动发送是两项独立设置。

## 服务端与数据流

**部署在一起，职责分开。** Gateway 启动时加载 Core，在同一进程处理私聊、模型和工具调用。Ombre Brain 继续独立运行。当前内嵌启动配置支持按需召回，关闭新对话自动写回。详见[总架构图与请求时序](docs/02-architecture.md)。

不同入口共享上下文，消息只投递到对应渠道。普通 Orange Chat 网关凭证仍走原有路径。共享对话需要专门绑定，旧历史不会自动导入。

| 模块 | 职责 |
| --- | --- |
| [cynthia/](cynthia/) | FastAPI、SQLite 对话与版本、事件同步、摘要、用量、心情和主动联系决策 |
| [gateway_lab/](gateway_lab/) | 将 Core 嵌入现有网关，连接模型、工具、日记、费用和兼容接口 |
| [ombre_lab/](ombre_lab/) | 在隔离副本中验证 Ombre 记忆召回、投递和回执 |
| [tests/](tests/) | 模拟模型、跨端对话、流式协议、故障恢复和部署演练 |

手机负责展示、同步和需要用户授权的原生功能。模型、工具和后台任务集中在服务端，后台任务可单独选择经济模型。主动联系可以选择一个允许的私聊渠道，生成仅主人可见的草稿，或等待下次回看。实际外发默认关闭。详见[自主生活与预算](docs/05-life.md)。

手机连接嵌入式服务时填写 HTTPS 地址，例如 `https://gateway.example.com/api/companion`，应用自动追加 `/v1`。使用专用设备凭证。下方的本机 HTTP 模拟服务仅用于开发测试，手机端要求 HTTPS。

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

### 模拟服务与集成边界

- 实现了 [本地聊天、版本和记忆控制接口](docs/03-data-api.md)。已在临时库运行 Ombre 的 MCP 查询、记忆提交和手动反思。正式平台、设备配对和实际模型费用仍需单独验收。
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
| 多个 Agent 如何分工和交接 | [协作流程](docs/08-collaboration.md) · [当前交接](.agent/HANDOFF.md) |

## 下一次集成验收

已在隔离环境验证跨端接话及一问一答中的三次模拟推理记账。已在网关临时副本验证只读 MCP 授权及摘要池故障切换。两种流式工具格式和计费已用合成响应验证。[Ombre 隔离验证与复现](docs/experiments/ombre.md)覆盖两个模拟设备、独立回执、重启恢复和长问答全文提取。长问答需配套的 Ombre 候选补丁和显式容量配置。后续需要核对具体中转站的兼容性、实际扣费与真实模型的提取质量。

## 数据与凭证

常规测试请使用合成数据。网关与 Ombre 的隔离实验需要另行准备可信源码副本，详见[演练步骤](deploy/systemd/README.md)。真实人设、聊天、密钥、设备凭证、数据库和个人截图均不提交到 Git。正式启用范围以[验收记录](docs/07-roadmap.md)为准。
