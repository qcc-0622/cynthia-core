# Lune · 当前交接

[架构与职责](../docs/02-architecture.md) · [协作流程](../docs/08-collaboration.md) · [任务模板](TASK_TEMPLATE.md) · [验收记录](../docs/07-roadmap.md) · [历次交接](HISTORY.md)

## 开工基线

- **仓库**　`qcc-0622/cynthia-core`。本地集成分支 `lune-0.9-integration`，基线 `131f409`，组合 Android `384c864` 和服务端 `b39ad24` 得到 `4caabd4`。未改动 main 或远端开发分支。当前版本为 Android 0.9.4（15）和服务端 0.9.1。
- **东京首选**　[已安装试用版升级](../deploy/systemd/RELAY.md)只向旧网关回环端口发请求，手机地址、令牌、数据库和 APK 保持不变。上线以东京 Agent 的 gateway_pipeline 和 gateway_archive 验收为准。
- **内嵌方案**　Gateway 内嵌 Core，设备访问 `/api/companion/v1`。一位主人、一条私聊时间线。Lune 管设备与展示，Core 管消息、心情和主动决策，网关管上游、摘要池及工具，Ombre 独立提供长期记忆。内嵌启动默认关闭自动记忆投递。普通网关凭证仍走旧路径。
- **已验证**　集成测试使用模拟上游、临时数据库和本机回环。参见[本轮验收](../docs/07-roadmap.md#094-聊天工具与模型提问)。
- **未验收**　真机文件选择、录音、切后台、输入法与返回手势。未调用真实语音供应商，腾讯云和豆包凭证、格式支持与账单尚需核对。未连接正式服务、真实私聊或记忆库。
- **文档交接**　[增量协议](../docs/api/companion-v1-0.9.md)和[转写配置](../deploy/systemd/README.md#可选的网关转写)。数据库只向前升级到 v22，回滚先停服，恢复升级前的成对备份。网关转写默认关闭。旧客户端不支持提问卡片，混用期间可关闭 `core.ask_user`。详情接口仅开放给明确绑定的主人，先在隔离副本更新 Core，再检查 `bootstrap.features.tool_details`。

## 当前任务表

本表由当轮集成人维护。独立会话无法看见彼此未推送的修改。分派时共享同一份任务表版本或同一条调度消息，接手人回报基线及写入范围。可复制[模板](TASK_TEMPLATE.md)作为各自的任务说明。

| 任务 | 负责 Agent / 分支 | 基线 | 唯一写入范围 | 依赖 / 接口版本 | 状态 / 提交 / 验收 |
| --- | --- | --- | --- | --- | --- |
| 0.9 集成 | Codex · lune-0.9-integration | 384c864 + b39ad24 | Android、Core、测试及交接文档 | companion-v1-0.9 | 服务端 af02093，Android 974c239，验收见路线图 |
| 0.9.1 聊天气泡 | Codex · lune-0.9-integration | 24fcfd8 | Chat、Notes、Android 版本、界面测试与文档 | 沿用 0.9 协议 | 322fffd，验收操作栏收放、角标、复制和删除确认 |
| 0.9.2 提问卡片 | Codex · lune-0.9-integration | 322fffd | Android 聊天、思考、提问、发送、版本与测试文档 | 沿用 0.9 提问协议 | cbc4157，气泡内角标、选项、自填、跳过和草稿隔离通过，待真机验证 |
| 0.9.3 气泡角标 | Codex · lune-0.9-integration | cbc4157 | Chat、Notes、QuestionCard、Android 版本、测试与文档 | 沿用 0.9 协议 | 060bbae，单、双角标位置、边缘点击、弹窗背景与正文宽度通过，待真机验证 |
| 0.9.4 聊天工具 | Codex · lune-0.9-integration | 060bbae | Core 工具详情、模型协议、Android 聊天工具与模拟、测试与文档 | 先增加可选 tool_details，再接入手机 | 模型提问、权限、实时进度和折叠详情通过，待真机验证 |
| 东京并行试用 | Codex · lune-0.9-integration | 0d970a5 | systemd、试用配置生成器、验收与说明 | Gateway 436af11 | [交给东京 Agent](../deploy/systemd/TRIAL.md)，本地模拟通过，线上未执行 |
| 原网关转发 | Codex · lune-0.9-integration | 0dab1e8 | Core 聊天、网关转发、部署、联调及文档 | 旧网关 /v1/messages | 本地通过，等待东京升级 |

## 可并行的下一轮验收

以下是候选工作，尚未分派。确认范围后再写入上表。

- Android 可用离线数据验收相册、预览收回、键盘和通知。记录 Android 版本、机型、复现步骤和录屏是否脱敏。
- Core 与网关可用合成会话核对新旧入口分流、滚动摘要池、最新一轮用量与缓存回执。
- 渠道与生活可用假平台核对静默、前台优先、只选一个渠道和投递不明时不重发。
- 集成可在临时库验证设备鉴权、事件补拉与版本切换。部署演练请按[手册](../deploy/systemd/README.md)区分隔离环境和正式环境。
