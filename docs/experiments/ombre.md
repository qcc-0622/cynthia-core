# Ombre Brain 隔离验证

2026-12-29，Linux，Python 3.12，Ombre 9668bdf。只执行可信源码。Core 的常规测试不依赖相邻仓库或以下附加包。

## 复现

在 Core 根目录执行。第一组使用原版，预期有两项错误。第二组把三个候选补丁应用到全新临时目录，不写回原仓库。

```bash
work=$(mktemp -d)
python -m venv "$work/venv"
py="$work/venv/bin/python"
"$py" -m pip install -r requirements-ombre-lab.txt
"$py" -B -m tests.check_ombre ../cynthia-omber-brain

mkdir "$work/candidate"
git -C ../cynthia-omber-brain archive 9668bdf 'app/*.py' 'tests/*.py' | tar -x -C "$work/candidate"
git -C "$work/candidate" apply "$PWD/docs/experiments/ombre-decay-9668bdf.patch" "$PWD/docs/experiments/ombre-entities-9668bdf.patch" "$PWD/docs/experiments/ombre-full-session-9668bdf.patch"
"$py" -B -m tests.check_ombre "$work/candidate"
"$py" -B -m tests.check_long_sessions "$work/candidate"
```

tests/check_ombre.py 只复制列出的模块到第二层临时目录。清空进程环境，使用合成配置和临时身份，禁用 Git、外发通知和旧 Gateway 数据库，阻止 Python 进程发起 DNS、TCP 连接或子进程。ASGI 传输实际运行 Ombre 的 FastMCP、存储、检索、合并和反思代码。OpenAI SDK 收到固定文本和二维向量，聊天由测试网关回答。该脚本的隔离措施仅适用于可信代码。不会自动执行候选补丁。

## 原有六项检查

| 场景 | 9668bdf | 加候选补丁 |
|---|---|---|
| 空库衰减与两条低权重归档 | 计数器在循环内部初始化，空库报错，每轮还会清零 | 空库计数 0，两条归档计数 2 |
| 仅实体通道命中 | 索引查到编号时结果正文已构造，返回空串 | 移到重排前，MCP 返回正文，归档后不再返回 |
| 手机写入与第二个入口召回 | 通过 | 通过 |
| 手动反思无结果、再次成功、重启 | 通过 | 通过 |
| 直接请求旧摘要接口 | 保留前 4000 个字符 | 相同 |
| 不经回执服务重复 POST | 两次摘要，第二次合并 | 相同 |

最后两项是记录既有行为的测试。4000 字符是 Ombre 旧接口的会话摘要输入限制，与 Gateway 的多上游摘要池和人设预算无关。长问答的结尾可能丢失。直接 POST 的去重依赖旧 Gateway 数据库，未接入时同一个 fingerprint 仍能写入两次。Core 的[独立回执服务](../04-integrations.md#隔离记忆回执)只覆盖经它登记的请求。

联调另验证了错误凭证被拒、过短跳过、首次召回为空、跨重启命中后 activation_count 增加、暂停生效、感受落盘及心情基线更新。反思由测试手动调用 /dreamer-hook。没有运行每日任务、验证真实模型提取质量或测试正式存量记忆。

## 长问答全文提取

[全文候选补丁](ombre-full-session-9668bdf.patch)保留旧调用方的行为。Core 把一问一答连同角色标记和分隔符计入长度，超过 4000 字符时改用独立全文接口。同一轮沿用一个指纹、一次回执登记。一个模型请求内保留了前后文，模型有机会依据后面的更正理解前文。此前已写入的历史不自动重提。

tests/check_long_sessions.py 额外验证以下五项，需在带全文补丁的临时副本运行。

| 场景 | 验收结果 |
|---|---|
| 超过 16000 字符的中文和表情混合输入 | 开头说周六，中间改到周日，末尾指定地点。固定提取器同时看到三个位置和完整助手终稿才生成记忆。重放没有第二次摘要，第二设备请求包含新记忆 |
| 临界点 | 4000 字符走原接口，4001 字符含末尾表情走全文接口，两次均逐字核对模型输入 |
| 授权和容量 | 验证错误凭证、默认关闭、超出一字节和刚好装下。前三种没有调用提取模型 |
| 助手长回复与 JSON 修复 | 首次输出半截数组，纠错请求仍包含末尾约定和尾随空格。只写入修复后的条目 |
| 提取不完整 | 模型达到输出上限、持续返回坏 JSON、条目缺内容或输出为空时没有写入，回执保持 unknown |

测试中的容量是临时配置，常用示例为 96 KiB。它只限制输入正文的 UTF-8 字节数。上下文还包含提示词、可能追加的纠错指令及输出，必须按实际模型另留预算。真实模型是否记住细节、如何解决矛盾、费用和耗时均未验证。全文路径也不会扩大聊天时 breath 查询和召回的 4000 字符限制。

## 附加回归

另在只含 Python 源码的临时副本，以 pytest 和 pytest-asyncio 运行 Ombre 自带测试。原版及只加衰减补丁时均通过 47 项、失败 6 项，失败全部位于 test_entities.py。旧测试调用不存在的私有函数，或对同步方法传入 domain、使用 await 并假定返回字典。实体补丁另将这 6 项迁移到当前公开 API，验证去重、查询、删除和模糊匹配阈值。原两份补丁一起应用后通过 53 项，加入全文补丁后再次通过 53 项。原测试与迁移后的测试分开计数。

MCP 依赖启动时有 Pydantic lifespan 字段警告。复用环境包时 AnyIO 曾报告内存流未关闭，全新虚拟环境未复现该警告。长期运行的资源占用尚未验证。补丁仅在 Core 的 docs/experiments 保存，Ombre 检出副本和部署均未改变。
