# Lune · 多 Agent 协作入口

1. 开始前看 [README](README.md)、[当前交接](.agent/HANDOFF.md)、[架构图](docs/02-architecture.md) 和 [协作流程](docs/08-collaboration.md)。运行 `git status -sb`、`git rev-parse HEAD`，核对任务基线、范围和已有工作。
2. 同一轮由一名集成人统一登记分工与合并顺序。每项任务列出负责文件、依赖和验收条件。同一文件同一轮只有一个写入者，独立工作区使用各自分支。不要覆盖其他 Agent 或用户的未提交改动。
3. 默认只改本仓。共享 API、数据库迁移、模型路由、权限及费用改动先与受影响方对齐样例和兼容行为。同步修改实现、契约、测试和验收记录。保持协议标识 `cynthia`、Android 包名 `app.ccr.mobile` 和现有配置键兼容。
4. 使用临时数据、模拟模型和回环服务。真实聊天、人设、密钥和记忆库不进 Git。不要对正式 Ombre 做只读测试，检索可能更新活跃度。代码集成不包含生产部署或真实外发。
5. 修改方运行对应专项测试，集成人在合并结果上运行 `python -B -m unittest discover -v` 和受影响的 Android、回环或迁移测试。记录实际执行的命令、结果、跳过项和风险。按[任务模板](.agent/TASK_TEMPLATE.md)交回提交，集成人汇总 [交接](.agent/HANDOFF.md) 和 [验收](docs/07-roadmap.md)。
