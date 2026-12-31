# Lune · 东京服务器适配

手机 0.9.4 连接试用服务请按[东京 Agent 执行单](TRIAL.md)操作。它只运行 Lune，使用独立数据目录，旧网关保持在线。下文记录完整网关的历史演练与切换方案，不能和试用单元混用。

## 0.8.0 完整网关

此文档对应服务端 0.8.0。可配合 [Lune Android 0.8.2](../../android/README.md) 使用。原网关为 systemd + Python 3.10，Ombre 运行在 Docker。候选版本使用独立的 Python 3.12 虚拟环境，Gateway 与 Core 同一进程、一个 worker。请保留原系统 Python、原网关目录和原有启动单元。

## 给服务器 Agent

请先确认主人授权的阶段。这份文档本身不授权安装、接入账号或变更服务。若只获准演练，只执行下方「阶段一」。不要启动 lune-gateway.service，不修改 nginx、DNS、防火墙、现有进程、已有 Git 工作树或数据卷。只回报通过与否、耗时、内存峰值和脱敏错误。不要发送环境变量、密钥、数据库、完整日志或配置。

## 阶段一 · 隔离演练

适用于 Linux、systemd、Python 3.12 和受信的 Gateway 提交 `436af114f2a9546e338976d8bcaac467db79c742`。测试不下载模型。先确认磁盘与可用内存、Python 版本、systemd 版本、专用非特权账号 `lune-lab`。它应当没有 sudo、Docker 权限、登录密钥或正式数据权限。若缺少先决条件，报告所缺项，不要自动修改系统。确认 /opt/lune 是新的独立目录，已有文件和同名服务不能覆盖。安装前核对包的 SHA256，解包后可在 core 目录执行 `sha256sum -c SHA256SUMS`。

1. 将交付包中的 core 目录放到 /opt/lune/core。保留包内权限，目录和代码由管理员持有，服务账号只读。用本机既有的 Git 对象导出指定版本的 Python 文件。下方的 GW 指向该 Git 仓库根目录，以有读取许可的账号操作。只读 git archive 不带本地未提交文件、.env 或数据目录。

```bash
set -euo pipefail
: "${GW:?Set GW to the trusted Gateway checkout}"
cd /opt/lune
mkdir fixture
git -C "$GW" archive --format=tar 436af114f2a9546e338976d8bcaac467db79c742 -- 'gateway/*.py' | tar -xf - -C fixture
test -f fixture/gateway/main.py
test ! -e venv
python3.12 -m venv venv
venv/bin/python -m pip install --only-binary=:all: -r core/deploy/systemd/requirements-py312.lock
venv/bin/python -m pip check
```

2. 确认测试账号能读取 fixture、core 和 venv，不能写入三者。依赖下载只发生在准备阶段。锁文件固定了测试环境中解析出的所有版本，未固定平台轮子的哈希。演练用 IP 网络命名空间隔离，临时网关和模拟记忆服务只监听该空间的随机回环端口。进入演练后不再需要网络。不要去掉 PrivateNetwork 或改成 root 来处理兼容性问题。

3. 管理员仅校验并临时装入一次性测试单元。先确认 `systemctl show -p LoadState lune-rehearsal.service` 返回 not-found。测试单元没有自动重启和开机启动设置。它会占用最多 1 核和 256 MiB 内存，90 秒超时。以下示例使用运行时链接，重启后不会保留。

```bash
cd /opt/lune/core
systemd-analyze verify deploy/systemd/lune-rehearsal.service
systemctl link --runtime "$PWD/deploy/systemd/lune-rehearsal.service"
systemctl daemon-reload
systemctl start lune-rehearsal.service
systemctl show lune-rehearsal.service -p Result -p ExecMainStatus -p MemoryPeak
journalctl -u lune-rehearsal.service -n 40 --no-pager | grep 'PASS synthetic'
```

以本次运行的 Result=success、ExecMainStatus=0 和 PASS 行为准。成功退出后显示 inactive 正常。若要求移除本次临时链接，先核实 /run/systemd/system/lune-rehearsal.service 确实指向本次提交的单元，才移除该链接并执行 daemon-reload。不要操作已有的网关或其他 unit。

4. 测试会核对未登录与普通网关密钥被拒绝、设备登录、模拟 Ombre 的 MCP 召回、合成消息、SSE 补拉、用量、长轮询、双库备份及恢复。它不提供手机接入地址。不要用真实记忆或正式配置进行演练。普通用户也可在独立开发工作区运行 `python -B -m gateway_lab.rehearsal /path/to/gateway-checkout`，此方式没有 systemd 提供的操作系统级隔离。

**演练到此结束。** 后续阶段要另行决定，不能从试跑成功推定可以切换正式服务。

## 可选的网关转写

默认省略 `asr`，设备使用系统听写。只有在确认供应商、费用和音频处理条款后，才在本机的受限配置文件里加入下列字段。切勿将实际凭证写入仓库。

| 字段 | 取值 |
| --- | --- |
| `asr.provider` | 腾讯云一句话识别填 `hunyuan`，豆包录音文件极速版填 `doubao` |
| `asr.key_id` | 腾讯 SecretId 或火山 App Key |
| `asr.secret` | 腾讯 SecretKey 或火山 Access Key |
| `asr.micros_per_minute` | 必填整数，按每分钟价格乘 1,000,000 换算成人民币微元。仅在确认免费时填 0 |

运行时必须绑定主人设备。腾讯使用 `16k_zh`，豆包使用 `volc.bigasr.auc_turbo`。每次只处理一段录音，识别超时为 30 秒。反代需要允许最多 2 MiB 的二进制请求体，并给上传和识别留出足够时间。如果要求全程不落盘，检查反代和日志配置，关闭请求体缓冲与内容记录。Core 自身只在内存里处理音频和识别文字。

每次请求在调用上游前登记一笔，成功后按时长线性估算金额，四舍五入到微元。优先采用上游返回的时长。供应商的最低计费单位和套餐折扣可能产生差异。上游超时或失败会留在 `pending.asr`，需对照供应商账单核查，服务端不会自动重试。日用量的 `asr_usage` 单独统计，不影响主对话 token、缓存率或最新一轮回执。两家服务均只用模拟响应测试过。

## 阶段二 · 备份和恢复验收

演练库和正式库必须分开。正式备份前记录当前部署版本、原网关那一项本地修改、systemd 单元与环境、nginx 配置和容器版本、挂载清单、文件所有者与权限。任何凭证和原始数据都留在主人管理的加密存储。先核定磁盘，包括源快照、备份、恢复副本和最大单库的校验空间。不要用同盘唯一副本作为恢复保障。

- Gateway 与 Ombre 的外部数据使用 `gateway_lab.archive`。从一致、冻结或停写的文件系统视图读取。不可在运行中的服务目录上直接加参数假装已冻结。若要停服务，先获得维护窗口授权。工具本身不停止服务、不操作 Docker，也不判断文件系统是否已经冻结。
- 在仓库外按实际挂载点填写私有 JSON。每个名称对应一个绝对路径，包含网关 data、Ombre 三个绑定挂载和一个命名卷的数据内容，另列配置、日记或人设等未覆盖的数据。命名卷应通过受控快照导出。只映射所需数据，不挂 Docker 套接字或宿主机根目录。SQLite 需要整个父目录及日志文件。工具拒绝软链接、特殊文件、损坏的 SQLite 和已存在的目的路径。对于加密数据库或非 SQLite 的 .db 文件应使用来源系统的备份机制。

```json
{
  "gateway": "/frozen/gateway-data",
  "brain_a": "/frozen/brain-bind-a",
  "brain_b": "/frozen/brain-bind-b",
  "brain_c": "/frozen/brain-bind-c",
  "brain_volume": "/frozen/brain-volume"
}
```

```bash
cd /opt/lune/core
P=/opt/lune/venv/bin/python
"$P" -B -m gateway_lab.archive backup --sources-frozen /private/mounts.json /encrypted/backup-01
"$P" -B -m gateway_lab.archive restore /encrypted/backup-01 /encrypted/restore-01
```

- 对每个文件计算 SHA256，恢复时核对文件、目录、清单和 SQLite 完整性。清单只能检查损坏。输出为明文，目录 0700、文件 0600，不保留原属主、ACL 或扩展属性。恢复到新路径后按原清单恢复权限，并在断网副本中验证服务能启动和数据能读取。不能直接覆盖在线目录。正式启用前安排异机加密备份和定期恢复演练。建议每日快照、至少 7 个日版本和 4 个周版本。此包不创建定时任务，不会自动上传或删除旧备份。
- 已有 Lune 集成库单独使用下列命令。首次安装使用全新空目录。停止该实例、排空请求后，先备份再在副本升级。命令检查锁、外键与完整性，升级时跳过旧外发队列。stage 只供核验或经批准的切换，不要连接正式机器人来检查副本。

```bash
"$P" -B -m gateway_lab.snapshot backup /var/lib/lune /encrypted/core-01
"$P" -B -m gateway_lab.snapshot stage /encrypted/core-01 /encrypted/core-stage-01
```

## 阶段三 · 候选服务与反代评审

- 正式候选单元为 lune-gateway.service。使用与测试不同的非特权账号 lune。/opt/lune/gateway 需要完整且经审查的网关发布副本，含静态文件，不能用 fixture 代替。原工作树有未提交修改，先评估其必要性。管理员持有代码，仅允许服务写入其独立的 /opt/lune/gateway/data 和 systemd 创建的 /var/lib/lune。确认配置没有复用在线写库或符号链接。两个实例不能同时持有同一平台凭证、执行同一后台任务或写同一目录。
- 将 config.example.json 和 gateway.env.example 分别作为 /etc/lune/config.json 与 /etc/lune/gateway.env 的模板，使用受控的私有权限。检查原有环境变量格式适用于 systemd。不得在候选工作目录放 .env，不允许 DB_PATH、UPSTREAMS_FILE、AUTO_PRICES_FILE 覆盖专用路径。凭证互相独立，phone_token 至少 24 个可见 ASCII 字符。专用人设文件 /etc/lune/persona.txt 只供服务用户读取。配置中的模型引用必须能在候选网关中解析。初期关闭机器人、主动联系、记忆导出与真实后台任务。注意原网关启动时可能更新用量或模型价格、调度任务和输出配置差异。切换前逐项审核其配置和日志权限。
- 云端 Ombre 默认要求 HTTPS。只有明确配置 `brain_loopback_port` 且 `brain_url` 逐字等于 `http://127.0.0.1:该端口` 才能使用同机 HTTP。示例端口 18081 是占位值，不能猜测正式端口。确认宿主机该端口由目标 Ombre 独占，并只绑定回环。该模式不验证同机服务身份，不适合不可信的共享宿主机。禁止代理和重定向。Ombre 召回可能改变活跃度，使用真实库需要另行授权。
- 候选服务仅监听 127.0.0.1，示例端口 18765，可用 LUNE_PORT 调整。先核对站点完整路由及权限继承。若现有 /api/ 原样转发到同一进程，无需另增 location。需要分流时参考 nginx-location.conf，proxy_pass 不附 URI，保留完整路径，禁缓存和缓冲。使用 ^~ 时核对是否会跳过既有正则安全规则。使用受信 HTTPS 和访问控制。先做系统级 systemd-analyze verify 与 nginx -t，再决定是否启用。仅转发 Lune 子路径不能替代原有管理、聊天和工具路由。
- 获准切换后先暂停输入和后台任务，核对备份并排空队列，保证旧网关与新网关仅有一个业务写入者。验证原网关健康、Orange Chat、Lune 专用令牌、SSE 和长轮询。手机填写 https://目标站点/api/companion，客户端会追加 /v1。未验收前保持机器人和主动发送关闭。

## 回滚

若出现鉴权、路由、聊天、账单、内存或数据异常，停止放量。暂停入口与后台任务，记录切换边界并保全新库，先停候选进程再恢复旧 unit、原配置和原反代。确认旧网关健康与 Orange Chat 恢复，再恢复流量。不可让试验库重放旧消息。若切换后已经产生新消息或扣费，先离线对账再决定如何合并，不自动用旧快照覆盖新记录。若原数据受影响，恢复到新目录并离线验证，获得确认后再切换路径。
