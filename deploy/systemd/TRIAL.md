> 历史方案，直连模型。已有试用服务请使用[原网关升级单](RELAY.md)。

# 东京 Agent 执行单 · Lune 0.9.4 真机试用

目标是让主人在手机上通过原 HTTPS 站点的 `/api/companion` 使用 Lune。请执行部署并做无费用验收，保留原网关、Orange Chat、Ombre 和所有未提交修改。只向主人交付接入地址和设备凭证的安全领取方式。第一条真实消息由主人在手机发送。

## 边界

- 这次只使用 `lune-trial.service`。在独立进程内加载原 Gateway 的模型解析、定价和 Core，按部署时选定的配置访问真实上游及同机 Ombre。不会经过旧网关的 `/v1/messages`，不会同步后续模型配置修改、旧聊天、日记或旧账单。聊天使用新库，原来的 Orange Chat 入口继续工作。
- 仅开启前台聊天、最新用量、设备设置和内置提问。真实消息会消耗模型额度，可能触发 Ombre 召回和活跃度变化。没有自动记忆写回。试用时关闭机器人、主动联系、额外 MCP、云端转写、后台模型和摘要池。不要用正式记忆做探针。
- 运行环境为原机 systemd、独立 Python 3.12 和一个 worker。先确认源网关的服务名、工作目录、数据目录、未提交文件的影响、原健康基线、Ombre 回环端口、TLS 域名、剩余内存和磁盘。确认已有可恢复备份。若已有同名目录、用户、服务、端口、路由或来源不明的配置，先停在冲突点并报告。不要重置或拉取旧工作树，禁止共用写库和拷贝整套 .env。
- 仅按主人现用的聊天站点、模型、分组和人设配置。缺少人设或模型选择不唯一时，只向主人索取缺少的选择。不要猜测价格、伪造令牌、默认换站或降级到其他模型。当前支持有明确价格、流式用量且返回相同模型 ID 的 Anthropic Messages 或 OpenAI Chat Completions，暂不支持 Responses。模型输出额外 thinking 块也可能不兼容。
- 保持所有秘密在服务器本地。不要把密钥、令牌、人设、聊天、数据库、配置全文或完整日志发到聊天、Git 或公共链接。关闭命令跟踪。禁止把任何密钥放进参数、URL 或 shell 历史。

## 1 · 准备代码与验证

下载包时先用主人提供的独立 SHA256 校验。使用 Git 时从 `qcc-0622/cynthia-core` 的 `lune-0.9-integration` 导出主人注明的提交到独立目录。包内 `core` 就是下文的 SRC。通过 Git 取源时只需导出 cynthia、gateway_lab、deploy/systemd、requirements.txt 和 tests。以下命令在同一个非 root 管理员 Bash 中执行，具备 sudo 权限。先在本机设置 SRC、GW、DATA 为对应的绝对路径。GW 是原网关仓库，DATA 是已核实的网关 JSON 目录。不得使用已运行服务的账号构建。

```bash
set -euo pipefail
set +x
: "${SRC:?}" "${GW:?}" "${DATA:?}"
BASE=/opt/lune-trial
REV=436af114f2a9546e338976d8bcaac467db79c742
if test -f "$SRC/SHA256SUMS"; then (cd "$SRC" && sha256sum -c SHA256SUMS); fi
git -C "$GW" cat-file -e "$REV^{commit}"
python3.12 -V
for path in "$BASE" /etc/lune-trial /var/lib/lune-trial /etc/systemd/system/lune-trial.service; do
  sudo test ! -e "$path" && sudo test ! -L "$path" || exit 1
done
if getent passwd lune-trial || getent group lune-trial; then exit 1; fi
test "$(systemctl show -p LoadState --value lune-trial.service)" = not-found
test -z "$(ss -H -ltn 'sport = :18765')"
umask 022
sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755 "$BASE"
mkdir "$BASE/core" "$BASE/host"
cp -R "$SRC"/{cynthia,gateway_lab,deploy,tests,requirements.txt} "$BASE/core/"
test -z "$(find "$BASE/core" -type l -print -quit)"
git -C "$GW" archive "$REV" -- 'gateway/*.py' | tar -xf - -C "$BASE/host"
test -f "$BASE/host/gateway/main.py"
test ! -e "$BASE/host/.env"
python3.12 -m venv "$BASE/venv"
P="$BASE/venv/bin/python"
cd "$BASE/core"
"$P" -m pip install --only-binary=:all: -r deploy/systemd/requirements-py312.lock
"$P" -m pip check
"$P" -sB -m gateway_lab.rehearsal --companion-only "$BASE/host"
"$P" -sB -m tests.check_systemd "$BASE/host"
sudo chown -R root:root "$BASE"
sudo chmod -R go-w,a+rX "$BASE"
sudo useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin lune-trial
sudo install -d -m 0750 -o root -g lune-trial /etc/lune-trial
sudo install -d -m 0700 -o lune-trial -g lune-trial "$BASE/host/data"
umask 077
PRIVATE=$(mktemp -d)
```

必须看到模拟聊天、备份恢复和两种进程重启的 PASS。Python 3.12 缺失时使用独立解释器，保留系统 Python 和原服务 venv。无法获取依赖时报告具体包名。

## 2 · 生成设备凭证与专用配置

用已有受信的本地管理手段写入以下文件，均属于当前管理员，权限 0600。不要打印其内容。若本机凭证只能由 root 读取，可将最少必要的源文件放进专用的私有临时目录，让 DATA 指向它。不得把原目录的读取权交给试用服务。

| 文件 | 内容 |
| --- | --- |
| `$PRIVATE/trial.json` | 形如 `{"site":"站点名","model":"纯模型名","group":"分组标签","brain_loopback_port":18081}`。端口只是示例，须核对监听归属。没有显式分组时省略 group，沿用网关选择规则 |
| `$PRIVATE/brain.token` | 同机 Ombre 的 X-Brain-Token，仅令牌 |
| `$PRIVATE/persona.txt` | 主人选定的人设原文，UTF-8，最长 32768 字符 |
| `$DATA` | 网关的 upstreams.json、settings.json，以及自动计价时的 auto_prices.json。只读 |

```bash
cd "$BASE/host"
PYTHONPATH="$BASE/core" "$P" -sB -m gateway_lab.trial_setup "$DATA" "$PRIVATE" "$PRIVATE/out"
for name in config.json persona.txt; do
  sudo install -o root -g lune-trial -m 0640 "$PRIVATE/out/$name" "/etc/lune-trial/$name"
done
for name in settings.json upstreams.json; do
  sudo install -o root -g lune-trial -m 0640 "$PRIVATE/out/$name" "$BASE/host/data/$name"
done
cd "$BASE/core"
sudo systemd-analyze verify "$PWD/deploy/systemd/lune-trial.service"
sudo install -o root -g root -m 0644 deploy/systemd/lune-trial.service /etc/systemd/system/lune-trial.service
sudo systemctl daemon-reload
sudo systemctl start lune-trial.service
sudo systemctl is-active lune-trial.service
sudo -u lune-trial "$P" -sB deploy/systemd/check_trial.py
```

等待启动完成再做本机检查。失败时只检查脱敏后的错误类别。配置生成器默认拒绝覆盖。核实安装后清理本次创建的私有临时文件。仅保留所需的受限配置和设备令牌。不得清理原网关文件或其他人的目录。

## 3 · HTTPS 接入和回退

1. 核对监听仅在 127.0.0.1:18765。确认目标站点是主人实际使用的 HTTPS 域名，DNS、证书、反代链和日志权限可信。检查 `/api/`、正则 location、鉴权和 header 继承。备份对应站点配置。将 `deploy/systemd/nginx-location.conf` 中的专用 location 放入该站点的 HTTPS server 块，保留既有安全控制。保持端口仅本机可达。无需改 DNS、云安全组或防火墙。
2. 执行 `sudo nginx -t`，通过后 `sudo systemctl reload nginx`。核对旧健康接口、Orange Chat 原路径和未授权的新路径。确认域名无误后，将 SITE 设为仅含小写主机名的已验证域名，执行下列命令。脚本只对该域名和本机发起 bootstrap 检查，无聊天、模型或记忆请求。若站点经过不可信第三方，先停下，不转发令牌。

```bash
: "${SITE:?}"
sudo -u lune-trial "$P" -sB deploy/systemd/check_trial.py --https-host "$SITE"
sudo systemctl show lune-trial.service -p ActiveState -p MemoryCurrent -p NRestarts
sudo systemctl enable lune-trial.service
```

3. 报告实际 HTTPS 地址 `https://域名/api/companion`、未登录和无效令牌 401、设备登录 200、版本、旧服务健康和资源情况。将 /etc/lune-trial/config.json 的 phone_token 只经主人的私密凭证管理渠道交付。若没有安全通道，只告知主人在服务器私密终端领取的方式。不要把上游、网关或 Ombre 令牌交给手机。手机端点「离线演示 → 网关连接」，填地址和设备凭证，测试后「保存并进入聊天」。地址末尾不加 /v1。
4. 首条真实消息让主人自行发送。检查流式回复、用量和工具卡片，并观察内存、错误及扣费。模型拒绝或账单不明时先核对用量，不自动重试。新聊天库和模型回执在 /var/lib/lune-trial，纳入独立备份。
5. 如出现异常，撤销本次新增的 location，保留并发变更，`sudo nginx -t` 成功后 reload，执行 `sudo systemctl disable --now lune-trial.service`。核对旧服务和站点，保存试用库以便核账。不要覆盖原网关或 Ombre 数据。
