# 08 · 多 Agent 协作

[当前任务表](../.agent/HANDOFF.md) · [任务模板](../.agent/TASK_TEMPLATE.md) · [架构图](02-architecture.md) · [验收记录](07-roadmap.md)

## 发给新 Agent 的开工说明

复制以下内容，将方括号替换为实际分工。不同会话使用相同的基线提交和任务表版本。

```text
项目为 qcc-0622/cynthia-core，本轮基线 [提交号]，任务表 [版本或链接]。
你负责 [任务编号与目标]，只修改 [路径]，与 [依赖任务] 共用 [接口样例版本]。
先读 AGENTS.md、.agent/HANDOFF.md、docs/02-architecture.md 和 docs/08-collaboration.md。
核对本地提交和工作区，简报范围与依赖后继续。碰到文件冲突或接口变动，列出影响并先做独立部分。
用合成数据验证 [验收条件]。交回提交号、变更路径、测试结果、风险和未测项。
由 [集成人] 统一合并。不要操作正式数据、联系真实平台或部署。
```

## 同一轮如何开工

1. 集成人先确定本轮目标、完成条件、基线提交和合并顺序，在任务表或同一条分派消息中列出每个 Agent 的写入范围。给不同会话传递同一个提交号和同一版任务单。没有共享工作区时，尚未推送的文件对其他会话不可见。
2. 各 Agent 运行 `git status -sb`、`git rev-parse HEAD`，回报任务编号、实际基线、计划修改的文件和依赖。基线不一致时先对照差异。保留本地改动，不用重置或强推同步。
3. 独立工作区使用各自分支，例如 `task/usage-api` 和 `task/usage-ui`。若共用同一个检出目录，不要同时切分支、执行全量暂存或改写同一个文件。分别暂存明确的路径，由集成人统一检查最终差异。
4. 接口有变化时，先共享一份带版本的输入输出示例。客户端可按合成样例开发，服务端按同一份样例写测试。需要增加文件或更改契约时先向集成人说明影响，更新受影响任务的约定，其余独立工作继续。

## 文件分工参考

这些是可组合的职责，具体负责人以当轮任务表为准。表里列出的公共文件容易发生冲突，分派时明确唯一写入者。

| 工作 | 常见写入范围 | 需要一起核对 |
| --- | --- | --- |
| Android 展示与交互 | `android/app/src/main/java/app/ccr/mobile/` 下对应页面、组件及 Android 测试 | 网络字段集中在 `Gateway.kt`，页面状态集中在 `CompanionState.kt`。多人写页面时单独分配这两个文件及 `MainActivity.kt` |
| 消息、历史和版本 | `cynthia/runtime.py`、`store.py`、`versions.py`、`context.py` | 消息编号、事件顺序、已选回复、幂等与恢复。迁移编号和事务入口由同一人统筹 |
| 网关、模型和记忆 | `gateway_lab/`、`cynthia/integration.py`、`gateway.py`、`ombre.py` | 摘要多上游轮询、每次调用的回执、工具权限和记忆副作用。相邻仓库默认只读 |
| 心情、计划与联系 | `cynthia/life.py`、`affect.py`、`mood.py`、`initiative.py`、`outreach.py` | 前台优先、静默、预算、允许考虑的渠道和允许投递的渠道 |
| 私聊适配与投递 | `cynthia/private.py`、`telegram.py`、`delivery.py` | 绑定身份、投递回执、跨端去重。与生活模块共享的数据结构单独指定负责人 |
| 公共接口与集成 | `cynthia/api.py`、协议样例、跨模块测试、部署和交接文档 | 汇总各方字段和迁移，指定公共文件负责人。构建版本号、README、验收记录由集成人收口 |

## 例子：最新一轮的用量

假设要在聊天里显示一个新增的缓存指标，任务可以分成以下三部分。

- **接口负责人**核对 [Core 用量接口](../cynthia/api.py) 和 [协议样例](03-data-api.md)。给出字段名、单位、缺失语义、所关联的消息和回复版本，附成功与无数据样例。保留 `GET /v1/usage/latest` 的 `{"latest": null}` 情况。
- **网关负责人**核对请求回执和[统计逻辑](../cynthia/metrics.py)。区分聊天、工具多次推理与后台摘要，说明哪些费用汇总，哪些数据属于最后一次请求。不能用一个固定值替代缺失的供应商数据。
- **手机负责人**核对 [用量展示](../android/app/src/main/java/app/ccr/mobile/Usage.kt) 和 [聊天页](../android/app/src/main/java/app/ccr/mobile/Chat.kt)。验证旧服务器不返回该字段、重新生成后切回旧答案、当前数据缺失时不会显示上一轮的值。

集成人用同一份合成对话检查回执、接口和界面。若样例改动，更新样例版本，明确哪些任务需要重测。没有协议变更的纯视觉任务无需走字段对齐流程。

## 验证与合并

以下命令从仓库根目录运行。环境准备见 [README](../README.md) 和 [Android 构建说明](../android/README.md#构建和验证)。

| 范围 | 验证命令 |
| --- | --- |
| 服务端基线 | `python -B -m unittest discover -v` |
| 聊天、版本和事件 | `python -B -m unittest -v tests.test_api tests.test_versions tests.test_live` |
| 费用、工具与摘要 | `python -B -m unittest -v tests.test_metrics tests.test_tool_loop tests.test_pool` |
| 心情、联系和渠道 | `python -B -m unittest -v tests.test_affect tests.test_outreach tests.test_private tests.test_telegram` |
| Android 页面、动效与静态检查 | `./android/gradlew -p android :app:testDebugUnitTest :app:lintDebug` |
| Android 与临时 Core 回环联调 | `python -B android/check_loopback.py` |
| 预览包 | `./android/gradlew -p android :app:assemblePreview` |

- 修改方交回实际提交、改动路径、测试命令和结果，明确未测部分与回退方法。测试夹具只用合成数据。多个 Gradle 任务共用同一构建目录时按顺序执行，避免覆盖报告。
- 集成人先核对基线和文件交集，再按依赖顺序合并。可新增的兼容字段先合并提供方，再合并使用方。破坏性改动应先设计过渡期和回退路径。合并后执行 `git diff --check`、全量服务端测试及受影响的组合测试，核对最终状态。
- 更新[当前交接](../.agent/HANDOFF.md)和[验收记录](07-roadmap.md)，区分本地模拟、回环、隔离副本、真机和正式启用。按用户授权推送时，核对远端分支头和本地提交一致。推送代码不等于上线、启用真实投递或访问正式记忆库。
