# Lune 服务端部署

东京的原生 Gateway 请优先使用 [0.8 systemd 试运行指南](systemd/README.md)。下文保留已有网关镜像时的可选方案。两种部署均使用相同的应用协议。不要同时对同一套个人数据启动两个服务。

## 0.7 网关镜像试运行

这个入口在原 Gateway 应用中挂载 `/api/companion`。共用一个监听端口，一个聊天队列和一个生活调度器。Ombre 仍为独立服务。当前只验过隔离副本和合成数据，尚未用服务器镜像构建或切换线上服务。

## 首次演练

1. 准备可信的 Gateway 基础镜像，Linux、Python 3.11 以上，包含原网关依赖、静态资源和能导入 `gateway.main` 的工作目录。镜像本身不能带私人数据。检查原镜像的入口脚本，新镜像会改用 `gateway_lab.launch:factory`，需要保留的初始化逻辑应先移入演练配置。
2. 在仓库外准备权限 0700 的配置目录和全新状态目录。把 `deploy/config.example.json` 复制为配置目录的 `config.json`，同目录放 UTF-8 的 `persona.txt`。用合成人设、隔离模型、独立 Ombre 副本及专用凭证，配置文件权限 0600，保证容器运行用户能读取配置并写入状态。不要填写正式服务地址。Ombre 检索本身可能更新活跃度。
3. 根据原网关部署另写本地 Compose 覆盖文件，保留其必需的环境、静态目录、网关存储和网络配置。所有存储都指向隔离副本，关闭其他定时任务、外发和回调。不要让两个实例共用同一可写库。示例只给出新增的挂载项，未包含原网关环境。只运行一个 worker。
4. 填写下面三个环境变量后在 Core 根目录检查最终 Compose 配置。基础文件只绑定宿主机回环地址。确认隔离条件，再执行 build 和 up。

```sh
export GATEWAY_IMAGE=gateway:lab
export CCR_SECRET_DIR=/srv/ccr-lab/secrets
export CCR_STATE_DIR=/srv/ccr-lab/state
docker compose -f deploy/compose.yaml -f /srv/ccr-lab/override.yaml config --quiet
docker compose -f deploy/compose.yaml -f /srv/ccr-lab/override.yaml build
docker compose -f deploy/compose.yaml -f /srv/ccr-lab/override.yaml up -d
```

宿主机默认端口 18765，可用 CCR_PORT 改。先检查 Gateway 原有路由和专用设备验证。手机通过可信 HTTPS 反代连接 `https://gateway.example.com/api/companion`，保留 Authorization 请求头，关闭事件流缓冲、缓存及敏感日志。只开放所需路径，管理界面仍需独立保护。确认普通网关密钥无法读生活页，检查聊天、最新回执和日记。先看静默决策，再考虑单独启用任何发送能力。

## 参数

- `phone_token` 使用独立的高熵随机令牌，至少 24 个可见 ASCII 字符。不能复用 Gateway、Ombre 或机器人凭证。仅主人设备使用。空模板会拒绝启动。
- `brain_url` 指向受信的 HTTPS 根地址，使用 `brain_token`。默认不拼接画像，不向 Ombre 自动导出聊天。打开 `include_portrait` 后会在启动时读取画像。
- `chat` 指向已启用且具备密钥、价格和 HTTPS 上游的 `站点::模型`。支持 Chat Completions 或 Anthropic Messages。后台的 `mood`、`outreach`、`draft` 分别提供心情、决策和起草模型列表。可以和聊天共用，也可独立选择。用空列表禁用候选。实际开关和模型在主人设置页选择。
- `summary_targets` 留空会停用摘要池。开启时仅允许列出的同计价单位目标，顺序和冷却沿用原网关，每次最多三次。后台预算开启时需在 `ceilings` 给出各用途与模型的可信费用上限，含重试。没有上限的任务会暂停。
- `tools` 默认为空，逐项配置已有只读工具的 name、url、auth_env_var。要与网关的工具登记及授权相符。
- `ccr_delivery` 默认关闭。`telegram` 需整数 user 与 credential。`qq` 和 `wechat` 各需字符串 app、user、credential。分别对应 QQ 应用 ID、私聊 openid、应用密钥和 iLink 机器人 ID、私聊用户 ID、机器人令牌。仅可用独占的测试机器人。配置后会接收并回复绑定用户的私聊。QQ 需要可用的 WebSocket 事件权限。微信需要有效会话上下文。两个渠道都要另设 `allow_initiative` 为 true，才能在主人端允许主动发送。更换绑定后重新授权。未知回执不自动重发。
- `huawei` 为可选实验项，使用 token_file 指向容器内只读授权文件，collectors 按 steps、sleep、heart、oxygen 指定各自的单一采集器 ID。睡眠另需按该来源的定义填 asleep_codes 整数数组，排除清醒状态。访问令牌由外部维护，按请求重读。没有内置登录和刷新。需先核实区域、接口权限、字段与采集器，当前只验证了模拟样本。

## 备份、升级和回退

仅针对已有的集成版 `core.db` 与 `inference.db`。原网关和 Ombre 必须分别使用各自的备份流程。首次新增 Core 直接用空目录。本工具不导入旧客户端聊天或移动记忆库。

等聊天和投递结束，停止使用此库的服务，在安装了依赖的 Linux 环境执行。备份与演练目的目录必须不存在，父目录应当私有。

```sh
python -m gateway_lab.snapshot backup /srv/ccr-lab/state /srv/ccr-lab/backup-01
python -m gateway_lab.snapshot stage /srv/ccr-lab/backup-01 /srv/ccr-lab/stage-01
```

工具使用 SQLite 在线备份接口、文件锁、完整性及外键检查。stage 只升级新副本，拒绝排队中或运行中的聊天，跳过旧投递队列并隔离结果未知的外发。恢复副本后重新确认发送授权和计划。只给演练实例挂载 stage 目录。若验收不通过，停止演练实例并恢复原镜像和原目录，先复核外发记录。旧库不会包含切换后产生的新消息，两个副本不会自动合并。
