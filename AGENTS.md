# Cynthia Core 协作约定

- 先看 README.md、.agent/HANDOFF.md 和 git status。以 docs/07-roadmap.md 区分已验证、提案与未启用阶段。
- 工作区另有相邻仓库，Core 的实现和测试默认只改本仓。并行工作时按文件分工，汇总方负责接口和组合测试。
- P1 保持离线可复现。使用临时文件、模拟模型和回环端口。真实聊天、人设、记忆、供应商密钥及数据库不进 Git。不要使用正式 Ombre 检索做只读测试，检索可能写回活跃度。
- 运行 python -m unittest discover -v 验证。修改协议时同步更新样例、测试和验收记录。交接时写明未完成项和实际运行范围。
