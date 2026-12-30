# 历史交接 · 从早期实验至 Lune Android 0.8.2

这些记录反映各次交接时的状态。当前架构与任务安排见[当前交接](HANDOFF.md)。

## P2 历史记录

- 见[验收记录](../docs/07-roadmap.md)、[客户端协议](../docs/03-data-api.md)和[集成边界](../docs/04-integrations.md)。2026-12-28 完整测试两次各 70 项通过，附加格式检查 2 项通过。只改 Core，未提交、推送或部署。Starlette 测试客户端仍有 httpx 弃用提示。
- `python -m cynthia` 保留 P1 回环固定回复。`python -m tests.lab --summary economy` 演示 P2 的 15 轮模拟对话。摘要模型默认关闭。仅限合成数据和模拟传输，勿触碰真实记忆服务或将 Core 请求回退给常规聊天代理。
- api.py 为 HTTP 入口。runtime.py 将摘要与聊天分流，integration.py 管理模型引用、请求和预算，context.py 包含 v4 迁移与历史窗口，privacy.py 筛查部分凭证，store.py 负责 SQLite 事务和账本，versions.py 负责回复版本。gateway.py 和 ombre.py 负责协议。
- 当前采用字节估算，可为聊天和摘要分别注入计数器。预算不等于费用限额。记忆暂停会停止新摘要，但主聊天保留历史。删除已投递的内容仍需核对远端。
- 网关现有摘要函数依赖配置并可能自动切换上游，尚无内部推理端点。下一步可用隔离服务验证网关受理、幂等、计费回执和模拟只读工具环路。未明确范围和额度前不使用正式上游。
- 用户要求做前端前先告知，等看过渲染再决定。Web 和 Android 均未开始。

## 2026-12-28 · 网关跨仓测试补充

- 用户说明摘要池多上游轮询是有意设计。保留池，Core 只标明用途与逻辑路由。详见[隔离验证记录](../docs/experiments/gateway-pool.md)。本轮只新增测试、记录与候选补丁，没有改动应用代码或网关检出副本。
- 可选诊断 tests/check_gateway_pool.py 对网关 436af11 有 4 项失败。会话与全局摘要未完整结束仍可能落库，压缩有同类问题，全局首次重建对 None 取长度，最后失败目标没有记冷却。临时副本候选改动通过全部 10 项诊断和网关原有相关测试。未部署。
- 网关内部入口仍由测试桥模拟，费用为虚构值。已有 MCP 注册项对 chat 调用拒绝。不得以 job 或 admin 代替真实聊天来源。仍需解决多上游分次计费、单目标兜底成本与超时策略。前端尚未开始。

## 2026-12-28 · P3 当前状态

- Core 工作区新增 gateway_lab 独立 ASGI 服务、v5 账本、只读工具续调和恢复。用 `python -m tests.tool_lab` 演示，一次读取天气和一次读取日历，三次推理分别结算，最终只提交一对问答。纯文本入口默认不启用工具。启用时暂存中间文字，终稿到达才展示。
- 完整测试 89 项通过，格式检查 2 项通过。跨仓诊断原版 7/11，候选临时副本 11/11，新增双工具与真实摘要池选路组合测试两份都通过。见 docs/07-roadmap.md。只用模拟上游与临时数据库，无真实费用。未改相邻仓库、推送或部署。
- 后续建议在隔离 Gateway 副本对接内部入口，验证两种供应商的结构化工具块与 chat 只读权限。不能用会扁平化工具块的旧转换路径。继续保留网关摘要池选路，解决故障转移分次核账、超时、费用上限和授权变更。未接真实数据或写工具。Web 和 Android 开始前先告知，等用户看渲染再决定。

## 2026-12-28 · P3 只读 MCP 和摘要池分账

- 见 docs/experiments/p3-guards.md。Core SQLite v6。只修改 Core 工作区。网关 436af11 的两个候选补丁仅在临时副本验证。授权绑定单次推理、工具、站点和版本。工具清单每次生成前查询。原网关未开放 chat。
- 常规 97 项、格式 2 项、网关 MCP 联测 12 项均通过。两补丁组合副本通过原网关相关测试 57 项和摘要池检查 11 项。工具和上游均为模拟数据。模型重试明细保存在 usage.charges，金额只统计顶层。未知调度禁止重发，分项可在隔离网关单独查询。
- 后续优先验证 OpenAI 和 Anthropic 流式工具块、按次供应商用量和未决对账。不要把内部已重试的 summarize_messages 当作单次 send。尚未接正式数据、写授权、前端或服务器。Web 和 Android 仍需先告知并等用户看过渲染。

## 2026-12-29 · P3 流式工具与本地写审批

- 最新验收见 docs/07-roadmap.md。Core v7 完整测试 112 项、格式 2 项、临时网关 MCP 13 项和组合补丁副本摘要检查 11 项通过。只改 Core 工作区，未提交、推送或部署。
- gateway_lab/providers.py 处理两种单工具 SSE。pricing.py 复用注入的网关分组定价入口和显式单位。普通文本支持实时分片，工具轮隐藏中间文字。只验证了合成响应、模拟价格、临时网关注册表和回环连接。
- 测试审批绑定指定设备，默认关闭，仅允许隔离库 lab.notes.create。等待最多 15 秒，期间会占用聊天队列。拒绝或过期会停止该次生成。任何外部 MCP 写操作继续禁用。实际服务不具备本地笔记事务的幂等保证。
- 后续可先做独立 Ombre 测试库联调及中转站格式兼容检查。真实调用、正式数据与费用尚未放行。不进入前端，先告知用户并等用户看过渲染。

## 2026-12-29 · P3 独立 Ombre 测试库

- Core v7，见 docs/experiments/ombre.md 和 docs/07-roadmap.md。常规两次各 118 项、格式 2 项通过。原版 Ombre 9668bdf 联调 4/6，自带测试 47/53。两份候选补丁在干净临时副本复测 6/6 和 53/53，含 6 项旧接口测试迁移。仅改 Core。未提交、推送、部署或访问个人数据。
- ombre_lab 为可选 ASGI 回执服务，测试通过 Ombre 的 receipts 参数启用。启动和定期仅核对 unknown 编号。回执落库前出错时保留未决，不自动重发。MCP 召回会写活跃度，反思会写感受，继续仅使用临时库。未启用付费模型和真实设备。
- 后续优先处理 Ombre 摘要前 4000 字符的长问答边界、原版独立去重及回执未决问题。保持 Gateway 多上游摘要池原有选路。P4 Web 和 Android 均未开始，开始前必须告知，等待用户看过渲染再决定。

## 2026-12-29 · T06 长问答完整输入

- cynthia/ombre.py 按整轮问答长度选路。超过 4000 字符只走 /api/ingest-session/full，校验指纹和 UTF-8 字节数。无需改 Core v7 库。原版 Ombre 没有该入口。见 docs/experiments/ombre.md 和 docs/04-integrations.md。全文补丁只在临时副本验证，须显式配置 dehydration.full_session_max_bytes。不能用真实数据做复现。
- Core 122 项、格式 2 项、三份补丁临时副本联调 6+5 项及 Ombre 自带测试 53 项通过。仅改 Core 工作区，未提交、推送、部署、调用付费服务或接触正式记忆。模拟模型能证明收到全文，无法验证真实提取质量。旧端原有截断行为保留。
- 已告知主人下一步到 P4 前端。尚未渲染或开发界面，等主人看过渲染并选定方向。既有 Gateway 轮询逻辑保留。

## 2026-12-29 · CCR 与网关集成

- 主人已看过概念图，当前先开发后端。手机称 CCR。目标是在网关里集中维护对话、用量、心情与主动状态。Core 可以作为网关内模块加载，先前的独立容器不是必要条件。实验代码在 gateway_lab/embedded.py。新 API 与参数见 docs/03-data-api.md，范围与复现见 docs/experiments/ccr.md。
- Core SQLite v9。两轮各 138 项、原网关格式 2 项与临时副本网关内嵌 1 项通过。可选检查依赖临时目录 /tmp/ccr-gw-test-libs。仅修改 Core 工作区，未提交、推送或部署。原网关仓库无改动。未连接正式数据，未运行真实模型、机器人或外部写工具。
- 下一步先解决旧入口与新入口的轮次归属及统一计费。旧路径对工具中间步和断连可能归档，禁止直接把所有 assistant 行当成最终回答。保持网关原摘要池。当前固定规则只用于模拟，两个计时器默认关闭，只试算无外发。客户端未开发，开始正式前端前先告知。

## 2026-12-29 · 共享入口阶段

- gateway_lab/embedded.py 可通过 compat_clients 绑定专用文字凭证，默认关闭。gateway_lab/compat.py 将两个协议与原生入口接入同一个 Runtime.submit。使用服务端上下文、工具与选中回执。gateway_lab/report.py 只读合并旧归档与新账本。旧网关密钥仍走旧路径。不得让内部推理再次通过旧归档链路。详见 docs/experiments/ccr.md 及 docs/03-data-api.md。
- Core SQLite v10，最终 146 项通过，原格式 2 项与真实网关源码副本模拟联调 1 项通过。可选联调用 /tmp/ccr-gw-test-libs 的网关依赖。只改 Core 工作区，无提交、推送、部署或生产接入。现有 Orange Chat 与网关仓库干净。
- 兼容客户端只返回终稿。没传独立消息 ID 时按历史指纹去重，需验证旧客户端的重试、后台任务和主动改答行为。旧历史未导入。下一阶段为服务端心情模型与可切换的后台模型配置，当前规则仍为模拟，主动外发未开启。正式前端动工前先告知主人。

## 2026-12-29 · 心情模型

- Core SQLite v11，cynthia/affect.py 定义模型输入与增量校验，life.py 负责串行任务和静默检查，mood.py 负责衰减与重算。正式使用前需备份。服务端模型白名单与网关 mood_providers 必须同时配置。默认关闭，mood_model 为 null 保持原离线规则。主人接口、模型样例和边界见 docs/03-data-api.md、docs/04-integrations.md。
- 最新 161 项测试、原网关格式 2 项、内嵌副本 1 项均通过。双模型路由使用模拟 HTTP 上游，未连接任何真实模型或记忆。只修改 Core 工作区。未提交、推送、部署或改动前端。
- 心情记录只影响主人读取和静默建议，未注入主聊天。实际角色表现、推理成本、日限与真实主动任务仍待验证。主人希望前端动工前先得到通知。继续保留现有多上游摘要池。

## 2026-12-29 · 主动联系的渠道决策

- 主人明确希望模型自主选择 QQ、微信、Telegram、Cynthia 或等待。cynthia/outreach.py 与 life.scan 已接入两个时钟。最近来源和渠道优先级只作模型参考，Core 复核授权和时效，不自动降级改投。默认不启用，私密默认 Cynthia，可指定其他信任渠道。v12 账本独立统计 outreach。接口见 docs/03-data-api.md，接入见 docs/04-integrations.md。
- 最终 175 项、网关格式 2 项、内嵌联调 1 项通过。使用合成模型、设备和临时数据库。网关副本可读日记和提醒，日历和记忆使用注入的测试快照。没有正式平台连接、个人数据、付费调用、外发、提交、推送或部署。Core 工作区未跟踪状态保持原样。
- contact 是建议，没有生成正文或投递。后续仍需实测模型判断、预算、平台就绪状态和去重投递。正式前端开始前先告知主人。

## 2026-12-29 · 主动草稿、回看计划、隔离副本联调

- 主人指定先做第 1、2、4 项，第 4 项只用隔离副本和本地模型，正式服务禁连。第 3 项预算管理本次未做。第 5 项 CCR 前端必须先跟主人沟通，尚未动工。只在 cynthia-core 本地工作区修改，未提交、推送或部署。
- SQLite v13。cynthia/initiative.py 生成主人可见的短期草稿和一次性计划，outreach.py 调用，life.py 定时领取。新增 GET /v1/life/initiative 和 DELETE /v1/life/plans/{id}。默认均未开启，已选渠道的计划和草稿需分别开 planning 与 draft_model。外发未实现，不会写聊天、记忆或平台。
- 最终 182 项、格式 2 项、网关副本 1 项。测试用模拟响应验证时间与计划，另在隔离副本中使用真实 Qwen3-0.6B、合成画像与记忆跑通生成。曾出现等待、复述、无关内容与虚构经历，不能用一次成功证明质量。联调脚本与依赖说明见 docs/04-integrations.md 及 docs/07-roadmap.md。
- 当前机器复现命令为 PYTHONPATH=/tmp/ccr-gw-test-libs:/tmp/ccr-local-model/libs /tmp/ombre-core.*/venv/bin/python -B -m tests.check_connected ../cynthia-gataway ../cynthia-omber-brain /tmp/ccr-local-model/qwen.gguf --scenario packing --require-draft。上述临时依赖和权重不入库，重建环境需按文档准备。未用个人数据、商业上游或正式 Ombre。

## 2026-12-30 · 安卓第一轮

- 用户确认灰粉紫 22 屏渲染稿，先提前开发第一轮，北京时间 08:05 再继续开发、测试与复核。新增 android 独立工程。未推送、未部署，未触碰相邻仓库与任何真实服务。禁止接触正式数据。调试签名保留在工作区外部环境变量 ANDROID_USER_HOME 指定的私有目录内，不提交密钥。
- 第一轮构建 debug 与 R8 preview 成功，后端 182 项、客户端 4 项、Robolectric 1 项及单独 check_loopback.py 回环联测 1 项通过。联测为 Kotlin 网络层连接临时 FastAPI 服务，内置规则回复。截图均为模拟 Android 14、3 倍密度、420 × 933 dp。APK 只验签与静态检查，尚未做真机验证。
- 参阅 android/README.md。使用 /workspace/jdk17、/workspace/android-sdk、/workspace/.gradle、/workspace/.android。离线测试使用 -Drobolectric.dependency.dir=/workspace/scratch/robo。体验包 /workspace/shared/downloads/CCR-0.1.0-preview.apk 和实际界面图册 CCR-android-0.1.pdf。尚待二轮检查跨端同步时序、取消和输入、窄屏适配、打包与复测。

- 主人要求先将第一轮推到 cynthia-core 再做第二轮。远端初始化前无任何分支。预览包、测试截图、设备凭证、数据库、构建目录与本机签名不入库。

## 2026-12-30 · 安卓第二轮

- 第一次推送后核对了远端默认分支 main，首版提交 a5199b6。按主人要求先推第一轮，再提前进行第二轮，第二轮改动暂存于本地分支 work。未部署。
- 安卓 0.2.0 已接通最后一条回复的版本、重试、选回和取消。服务端继续管理共享对话。聊天日期依据消息时间转换为手机本地日期，21 sp 窄屏回归场景和常规屏幕在独立 JVM 中执行。
- 测试与局限见 docs/07-roadmap.md。离线预览文件在 /workspace/shared/downloads/CCR-0.2.0-preview.apk 和 CCR-android-0.2.pdf。真实输入法、系统栏、凭证保存和生产环境表现仍待验证。继续只使用合成数据、模拟模型和临时库。

## CCR 第三轮和第四轮 · 本地预览

- 用户授权继续开发至第四轮。第三轮 f09cc85 主要是消息与附件，第四轮 0.4.0 包括工具、记忆、缓存、预算与相应测试。均只在 cynthia-core 本地开发，未推送这两轮，未修改原网关与 Ombre。验收和复跑情况见 docs/07-roadmap.md，协议见 docs/03-data-api.md。SQLite 迁移到 v15，新增依赖 Pillow。
- 预览包 /workspace/shared/downloads/CCR-0.4.0-preview.apk，图册 CCR-android-0.4.pdf。只用合成数据、隔离副本、回环端口与本地模型。继续避免读取正式数据和触发外发。未进入第五轮。真实模型公开摘要、视觉、手机系统选择器与持续运行行为需另行验证。
- 预算默认关闭。仅对 Core 四类后台任务生效，启用前需由网关配置 Services.background_costs 的可信最坏成本。余额保护读取本地监控缓存。网关摘要池选路未改变。工具由预配置目录和主人开关共同限制，未开放任意写操作。

## 2026-12-30 · 第五轮 CCR 0.5.0

- 仅在 cynthia-core 内开发。安装包和界面图册位于 /workspace/shared/downloads/CCR-0.5.0-preview.apk 和 CCR-android-0.5.pdf。仅本地提交，未部署或启用真实机器人。
- 见 docs/03-data-api.md 末节的 v16 示例。cynthia/delivery.py 持久化单渠道投递状态，telegram.py 提供可注入模拟传输的单人私聊。默认不启动机器人、不允许主动发送。连接真实服务需另获授权，避免装载个人数据、外部机器人或令牌。普通聊天和主动发送是两项不同许可。
- 后端 202 项、网关副本 16 项、安卓常规 9 项、独立回环 1 项通过。沿用上方本地模型命令，将 --require-draft 换成 --require-ccr 可以复现临时共享对话投递。未连正式平台。Android 使用 JobScheduler 做可选周期提醒，待真机验证通知权限、触达延迟与系统回收后的行为。

## Android 0.6.0 · 自定义手写思考

- 保留应用 ID 和 CCR 显示名，未决定新名字。自定义标签在设置的外观与字体页，默认 heart。Thoughts.kt 仅解析显式写在助手回复正文里的段落，Chat.kt 独立展示爱心与公开摘要星标。没有修改网关、历史原文或提示词。其他渠道可能显示原文。
- /workspace/shared/downloads/CCR-0.6.0-preview.apk 和 CCR-0.6-thoughts.pdf 已验证。202 项后端、13 项安卓常规测试和 1 项独立回环通过。待验证真机触控和长消息表现。未推送、未部署、未接正式服务。

## 2026-12-30 · 0.7 预览

- 验收结果见 docs/07-roadmap.md 末段，接口见 docs/03-data-api.md，部署模板及回退见 deploy/README.md。仅改本仓，仍只允许隔离副本和本地模型。未切换正式端口，未触碰真实记忆库，未使用任何真实机器人或健康凭证。
- Android 版本号 7，包名 app.ccr.mobile，继续使用 CCR 暂名。新增语音、健康、长轮询前台服务、流式刷新合并。保留 0.6 自定义标签与公开摘要。演示可直接查看健康示例。手写标签折叠只作用于安卓显示，外部文字客户端仍可见原文。
- 入口 gateway_lab.launch，默认关闭自动记忆导出。cynthia.private 仅支持指定私聊账号，cynthia.health 要求外部维护华为授权。授权变更要复核主动投递范围。升级仅使用单 worker 与新目录，勿将试运行连接到正式服务。
- 下一步是用隔离的实际 Gateway 基础镜像构建测试，并在手机验证语音、权限、省电、时延及覆盖安装。平台账号、真实健康数据、生产部署或推送须另行确认范围。App 新名字待定。

## 2026-12-30 · Lune 0.7.1

- 用户确认正式应用名 Lune，Cynthia 仍为聊天对象。版本号 8，保留 app.ccr.mobile、原签名和 cynthia 渠道 ID。设备授权、网络协议、网关与记忆服务未改动。
- 服务器由用户已有的 Agent 管理。deploy/preflight-agent.md 仅供用户转发，先收集脱敏部署条件。未联系该 Agent，未连接、部署或更改正式服务器，仍按隔离副本和本地模型验证。

## 2026-12-30 · Lune 服务端 0.8.0

- 仅更新 cynthia-core 工作区，Android 保持 0.7.1。测试与适配范围见 docs/07-roadmap.md 末段。无真实服务连接或数据操作。未推送、未将文件交给外部 Agent。
- deploy/systemd/README.md 为原生路径。gateway_lab.systemd_entry 从专用配置读取凭证，在独立目录挂载单进程网关。HTTP 仅在 brain_loopback_port 与字面地址严格一致时启用。rehearsal 隔离测试使用临时环境，archive 是停写状态下的外部数据冷备。原 snapshot 只处理集成版双库。
- 用户提供的服务器报告显示网关为 436af11 和一项未提交修改，原 venv 为 Python 3.10。不可直接替换该工作树。下次先由用户决定是否让当地 Agent 运行一次性测试单元。正式网关、Ombre、备份与反代变更均需单独安排，勿使用正式库进行测试。

## 2026-12-30 · Lune Android 0.8.1

- Android 版本号 9。Notes.kt 绘制两个图标和行内内容，Chat.kt 负责展开时的列表定位，MainActivity.kt 负责页面切换和保留展开状态。仅对演示数据和临时服务做验证。未改服务端、模型、记忆库或网关协议。
- 动效复现见 android/README.md。使用测试画面的离线演示消息「又是你喜欢的白色洋桔梗？」可同时检查心声与思考摘要。后续真机检查重点为连续轻点、长消息滚动和软键盘升降。

## 2026-12-30 · Lune Android 0.8.2

- 版本号 10。MainActivity.kt 处理图标底栏、主标签与子页面层级，Photos.kt 负责三处缩略图加载与全屏过渡。照片在进入可见聊天区域时会按需请求原有附件接口，未添加磁盘缓存、权限或 API。演示数据与测试照片仅在工作区使用。
- 继续使用 android/README.md 的 MotionTest 步骤可复现演示。真机优先检查相册和拍照草稿、状态栏与软键盘共存时的返回落点、横图完整构图及连续进入多层设置。未部署或更改正式服务器。
- 根目录 README 现提供手机构建、Core 模拟服务与两种部署入口。docs/preview/ 收录离线演示动图及 12 秒视频。验收结果见 docs/07-roadmap.md，未包含 APK 或调试签名文件。
