# 东京 Agent · 把现有 Lune 0.9.4 切回正在运行的原网关

这是对已运行的 `lune-trial.service` 的原地升级。请在东京主机执行，勿重装旧试用包。保留原设备地址、手机令牌、Core 双库、人设和 Orange Chat。没有改动原 Gateway、Ombre、nginx 或 DNS 的步骤。第一条真实消息由主人发送。

## 1. 核对

- 先确认实际运行的是 0.9.4 对应的试用单元，`/etc/lune-trial/config.json`、`persona.txt`、`/opt/lune-trial/venv` 和 `/var/lib/lune-trial` 确实属于这套服务。检查现有单元及 drop-in、未提交修改、日期、备份、内存和可用空间。现场如果定制过，特别是人设、模型、分组、价格、端口或权限，保留这些选择并核对差异。若实际服务与模板不符，先报告具体冲突，不要覆盖文件。
- 在本机确认原网关进程和监听归属。它应当是服务 Orange Chat 的原 Python 网关，支持 Anthropic `POST /v1/messages`、`/v1/models` 和 `/api/usage/daily`。只允许指向该进程的 127.0.0.1 端口。不能填 Lune、nginx、Ombre 或公网地址。无需开放新端口。确认原网关的 BP2、摘要池、缓存、Ombre 召回和写回开关符合主人当前设置。不要改变开关。
- 本次发言将进入旧网关的归档，按其现有配置写回记忆。之前的 Lune 对话保留在 Core，符合条件的旧轮次会随下一条消息发给网关做上下文，可能进入网关的原始请求归档与摘要。没有历史补发任务。不会同步 Orange Chat 本地聊天记录或客户端 MCP。删改 Lune 消息不能撤销旧网关已经写入的记录。
- 核对旧网关已有的可恢复备份。切换期间暂停手机发送，确认试用库没有排队、在途、扣费待确认或待投递任务。使用已部署的人设，确认与旧网关追加的提示没有重复。确认手机是否处于暂停记忆状态。不要擅自解除暂停。
- 不把凭证、人设、聊天内容、日志原文发回聊天或 Git。不执行真实模型测试。全程关闭 shell 跟踪。使用已知可信的原网关本机凭证，不能用手机令牌、上游密钥、管理员密码或记忆令牌替代。

## 2. 预演与配置

以下命令使用同一非 root 管理员 Bash。先验包的独立 SHA256 并解压到新的私有目录，SRC 指向其中的 core。也可从指定 Git 提交导出 cynthia、gateway_lab、deploy/systemd、tests、requirements.txt 到干净目录。不要拉取或重置现有工作树。GW 是本机原网关仓库路径。若已有新版目录、同名配置或 drop-in，检查上次执行记录，不要重复执行。

```bash
set -euo pipefail
set +x
umask 077
: "${SRC:?}" "${GW:?}" "${GW_PORT:?}" "${SITE:?}"
BASE=/opt/lune-relay
P=/opt/lune-trial/venv/bin/python
CONF=/etc/lune-trial
UNIT=/etc/systemd/system/lune-trial.service.d/40-gateway.conf
STATE=/var/lib/lune-trial
for path in "$BASE" "$CONF/relay.json" "$UNIT"; do
  sudo test ! -e "$path" && sudo test ! -L "$path" || exit 1
done
test "$GW_PORT" != 18765
sudo systemctl is-active lune-trial.service
if test -f "$SRC/SHA256SUMS"; then (cd "$SRC" && sha256sum -c SHA256SUMS); fi
test -z "$(find "$SRC" -type l -print -quit)"
PRIVATE=$(mktemp -d)
mkdir "$PRIVATE/gateway-src"
git -C "$GW" archive 436af114f2a9546e338976d8bcaac467db79c742 -- 'gateway/*.py' | tar xf - -C "$PRIVATE/gateway-src"
cd "$SRC"
"$P" -m pip check
"$P" -sB -m tests.check_relay_boot
"$P" -sB -m tests.check_relay "$PRIVATE/gateway-src"
```

测试只用临时数据库、模拟上游和记忆接口。第二条测试故意让模拟摘要池第一站返回 503，随后应看到 `PASS real Gateway`。不应在真实网关上模拟 503。

从服务器私密凭证渠道将原网关 GATEWAY_API_KEY 写到 `$PRIVATE/key`，仅一行纯值，权限 0600。请勿在终端打印。将下方 GROUP 设置成与现用模型对应的分组标签，没有显式分组时留空。CHANNEL 只在 Orange Chat 明确设置 X-Channel 时填相同值，否则留空。若原网关返回的真实模型 ID 和请求名不同，可按已验证的非敏感模型信息添加 `--reported-model`。请勿猜测。

```bash
sudo install -m 0600 -o "$(id -un)" "$CONF/config.json" "$PRIVATE/old.json"
sudo install -m 0600 -o "$(id -un)" /opt/lune-trial/host/data/settings.json "$PRIVATE/prices.json"
"$P" -sB -m gateway_lab.relay_setup --profile "$PRIVATE/old.json" \
  --prices "$PRIVATE/prices.json" --port "$GW_PORT" --group "${GROUP:-}" --channel "${CHANNEL:-}" \
  --key-file "$PRIVATE/key" --output "$PRIVATE/new.json"
sudo install -d -o root -g root -m 0755 "$BASE" "$BASE/core"
sudo cp -R "$SRC"/{cynthia,gateway_lab,deploy,requirements.txt} "$BASE/core/"
sudo chown -R root:root "$BASE/core"
sudo chmod -R go-w,a+rX "$BASE/core"
sudo install -o root -g lune-trial -m 0640 "$PRIVATE/new.json" "$CONF/relay.json"
cd "$BASE/core"
```

只读检查会请求模型列表与日用量，可能触发原网关已有的模型列表刷新。模型 ID 必须精确匹配。单轮费用沿用现有计价快照作估算，日用量直接读取原网关统计，包含 Orange Chat，不能再加一遍 Core 账本。若旧价格已过期，先在私有副本中校正。完成后按本机凭证管理规范清理本次创建的 PRIVATE 临时副本。

## 3. 仅切换 Lune

SITE 为主人现用、已核实 TLS 和反代归属的小写域名，不含协议、路径、端口。不要向第三方站点发手机令牌。记录备份目录。下面停服后若有失败，立即按第 4 节恢复试用单元。

```bash
BACKUP=/var/backups/lune-$(date -u +%Y%m%dT%H%M%SZ)
sudo install -d -m 0700 -o lune-trial -g lune-trial "$BACKUP"
sudo systemctl stop lune-trial.service
sudo -u lune-trial "$P" -sB -m gateway_lab.snapshot backup "$STATE" "$BACKUP/pair"
sudo -u lune-trial "$P" -sB -m gateway_lab.snapshot stage "$BACKUP/pair" "$BACKUP/check"
sudo install -d -m 0755 /etc/systemd/system/lune-trial.service.d
sudo install -m 0644 deploy/systemd/40-gateway.conf "$UNIT"
sudo systemctl daemon-reload
sudo systemd-analyze verify lune-trial.service
sudo systemctl start lune-trial.service
sudo -u lune-trial "$P" -sB deploy/systemd/check_trial.py --relay
sudo -u lune-trial "$P" -sB deploy/systemd/check_trial.py --relay --https-host "$SITE"
sudo systemctl show lune-trial.service -p ActiveState -p NRestarts -p MemoryCurrent
```

仅检查新功能标志、凭证、原网关日用量和旧服务健康。两次检查都应通过，`bootstrap.features.gateway_pipeline` 必须为 true，`usage/daily.source` 必须为 gateway_archive。若系统不支持 systemd 的 IPAddressDeny，仍需确认程序使用固定回环地址且未继承代理。回报这两个字段、旧网关健康、手机地址是否保持、是否使用分组以及是否有异常。无需再发令牌。

## 4. 回退与手机验收

仅撤销本次新增的 drop-in。确认是本次文件且备份目标不存在。如果尚未装入 drop-in，直接重新启动原试用单元。回滚不会删除网关已收的消息或撤回模型费用。不得用旧快照覆盖已新增聊天。

```bash
sudo systemctl stop lune-trial.service
sudo cmp "$UNIT" "$BASE/core/deploy/systemd/40-gateway.conf"
sudo test ! -e "$BACKUP/40-gateway.saved"
sudo mv "$UNIT" "$BACKUP/40-gateway.saved"
sudo systemctl daemon-reload
sudo systemctl start lune-trial.service
sudo -u lune-trial "$P" -sB deploy/systemd/check_trial.py
```

主人重开原 APK 后自行发第一条文字。验证原网关出现对应请求和一笔主聊天账单，核对缓存与用量。摘要和记忆由网关按条件处理，第一句不保证触发。网关不支持逐条禁归档，所以暂停记忆、敏感凭证、附件及引用受保护消息时会阻止发送。0.9.4 可能仅提示 409。日记、跨端同步、外部工具和手机上的召回详情仍不由该接口提供。
