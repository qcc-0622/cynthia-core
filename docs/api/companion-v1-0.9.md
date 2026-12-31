# Companion API v1 · 0.9 增量契约

适用：服务端 0.9.1（Core 数据库 `user_version=22`），Lune 0.9 客户端。本页只写 0.9 新增或改动的接口和 SSE 事件，未提到的接口保持 [03 · 数据与客户端协议](../03-data-api.md) 的行为。

- **路径**　下文 `/v1/...` 相对 Core 根地址。网关内嵌部署的设备地址是 `https://<host>/api/companion/v1/...`。接口返回的相对 URL（例如头像地址）同样相对 Core 根地址，客户端需要自己补 `/api/companion`。
- **鉴权**　所有接口都要求 `Authorization: Bearer <设备令牌>`。缺失或错误返回 `401 invalid_credentials`。"主人设备"指部署配置里的 owner 绑定（内嵌部署为 `phone`）。没配置 owner 的测试服务把每个设备都当作主人。
- **错误体**　统一为 `{"code": "<错误码>", "retryable": <bool>, "trace_id": "<32 位十六进制>"}`。客户端按 `code` 分支，不解析文案。下文"错误"一栏只列本页新增的错误码。通用错误还有 `422 invalid_input`（结构或字段不合法）、`404 not_found`、`403`（非主人设备，体为 FastAPI 默认的 `{"detail":"Forbidden"}`）。
- **兼容**　新增字段都是可选的。旧客户端忽略未知字段即可。旧服务端没有这些路由（返回 404），客户端应先读 `GET /v1/bootstrap`，按 `features` 决定是否显示对应功能。
- **字符偏移**　本页所有 `start`、`end` 都按 **UTF-16 码元** 计算，与 Kotlin/Java `String` 下标一致（emoji 等增补平面字符占 2）。区间左闭右开，作用于消息的原始 `content`（未经 markdown 渲染、未去掉心声标签）。

## 0. 启动信息 `GET /v1/bootstrap`

任意已绑定设备可读，响应带 `Cache-Control: no-store`。

原网关转发部署额外返回 `features.gateway_pipeline=true`。日用量从原网关读取，标记 `source=gateway_archive`，已包含该入口归档，不能累加本地账单。原网关没有逐轮禁归档开关，受保护发送返回 `409 gateway_archive_required`，事后跳过返回 `409 archive_managed_by_gateway`。暂停仅保护之后未发出的请求。原网关不提供对应轮次的召回和投递回执，Core 保留 unavailable，不能据此推断无召回。

```json
{
  "server_version": "0.9.1",
  "features": {
    "profile": true,
    "quote_v2": true,
    "assistant_quote": true,
    "tool_activity": true,
    "tool_details": true,
    "ask_user": true,
    "transcribe": true
  },
  "profile": { "...": "与 GET /v1/profile 相同" },
  "transcribe": {
    "formats": ["audio/ogg", "audio/wav"],
    "max_bytes": 2097152,
    "max_duration_ms": 60000
  }
}
```

- `features.tool_details` 仅对集成模式下明确绑定的主人设备返回 true。缺失或关闭时，仅展示工具摘要和状态。
- `features.ask_user` 表示部署配置打开了提问卡片（`ask_user`，systemd 示例默认 `true`，测试和模拟模式默认关闭）。模型是否真的会用，还要看主人是否在 `PUT /v1/controls` 的 `disabled_tools` 里关掉了 `core.ask_user`。
- `features.transcribe` 为 `false` 时 `transcribe` 字段为 `null`，此时 `POST /v1/transcribe` 返回 `503 asr_unavailable`。
- `transcribe.formats` 是**当前所配 ASR 供应商**支持的上传类型，见第 5 节。

`GET /v1/messages` 首页（不带 `before_seq`）的响应也会多带一个 `profile` 字段，内容相同，翻旧页时不带。

## 1. 名字与头像

服务端保存两份身份：`assistant`（助手）和 `user`（主人自己）。它们**只用于显示**。修改助手名字不改人设、提示词或记忆，模型仍按人设文件自称。Telegram、QQ、微信等平台上的昵称和头像在平台侧设置，不受影响。

### 1.1 读取 `GET /v1/profile`

任意已绑定设备可读，`Cache-Control: no-store`。

```json
{
  "revision": 4,
  "assistant": {
    "name": "Cynthia",
    "is_default": true,
    "avatar": {
      "version": 2,
      "url": "/v1/profile/assistant/avatar?v=2",
      "mime": "image/jpeg",
      "size": 512,
      "bytes": 48213,
      "updated_at": "2026-12-30T08:00:00.000Z"
    }
  },
  "user": {
    "name": null,
    "is_default": true,
    "avatar": null
  }
}
```

- `assistant.name` 永不为空，默认 `"Cynthia"`。`user.name` 默认 `null`，客户端自己显示"你"或"我"。
- `avatar` 为 `null` 表示用客户端内置头像。`version` 单调递增，换图或删图都会加一。`url` 带上 `v` 参数，便于客户端按地址缓存。`size` 是正方形边长（像素）。
- `revision` 是整份身份的版本号，任何改动（名字、上传或删除头像）都会加一。

### 1.2 改名字 `PUT /v1/profile`

只限主人设备。

```json
{"revision": 4, "assistant": {"name": "月"}, "user": {"name": "小满"}}
```

- `revision` 必填，必须等于当前值，否则返回 `409 profile_changed`。客户端应重读后再提交。
- `assistant`、`user` 都可省略，省略即不改。`name` 设为 `null` 表示恢复默认。
- 名字限制：去掉首尾空白后 1–32 个字符（按 Unicode 码点）。不允许换行、制表符等控制字符，不允许包含凭证特征（与消息的敏感检测相同）。服务端保存去掉首尾空白后的值。
- 成功返回更新后的完整 profile（同 1.1）。

| 错误 | 含义 |
| --- | --- |
| `409 profile_changed` | revision 过期 |
| `422 invalid_input` | 名字为空、超长、含控制字符或敏感内容，或者出现了未知字段 |

### 1.3 上传头像 `PUT /v1/profile/{role}/avatar`

`role` 为 `assistant` 或 `user`。只限主人设备。请求体是**原始图片字节**（不是 JSON，不是 multipart）。

- `Content-Type`：`image/jpeg`、`image/png` 或 `image/webp`。其他类型返回 `415 unsupported_image_type`。
- 请求体上限 4 MiB（4194304 字节），超过返回 `413 image_too_large`（服务端边读边计数，超限立即断开）。
- 解码后宽高都要在 64–8192 像素之间，总像素不超过 4000 万。动图只取首帧。
- 服务端处理：按 EXIF 方向转正，丢掉 EXIF、ICC、XMP 等全部元数据，透明区域铺白底，**居中裁成正方形**，缩到最长 512 像素（小图不放大），重新编码为 JPEG（质量 85，渐进式）。客户端可以先自己裁好正方形，服务端的居中裁剪就不会再动画面。
- 成功返回更新后的完整 profile。同时 `revision` 和该角色的 `avatar.version` 各加一。

| 错误 | 含义 |
| --- | --- |
| `413 image_too_large` | 请求体超过 4 MiB |
| `415 unsupported_image_type` | Content-Type 不在允许列表 |
| `422 invalid_image` | 无法解码、声明的类型与实际内容不符、尺寸超限或像素过多 |

### 1.4 删除头像 `DELETE /v1/profile/{role}/avatar`

只限主人设备。恢复客户端内置头像，返回更新后的 profile。本来就没有自定义头像时也返回 200，`revision` 不变。

### 1.5 读取头像 `GET /v1/profile/{role}/avatar`

任意已绑定设备可读，需要同样的 Bearer 头。返回 `image/jpeg` 字节。

- 响应头 `ETag: "a<version>"`，`Cache-Control: private, max-age=31536000, immutable`（同一个 `v` 地址内容不会变）。请求带 `If-None-Match` 且匹配时返回 304。
- 没有自定义头像返回 `404 not_found`。
- 查询参数 `v` 只用于区分缓存，服务端总是返回当前版本。

### 1.6 同步

身份改动后，服务端向所有在线的 `GET /v1/events` 连接推送**临时事件**（无 `id`，不推进游标，断线后不补发）：

```
event: profile.updated
data: {"revision":5}
```

客户端收到后重读 `GET /v1/profile`。每次（重新）连上事件流时也应重读一次 profile，或者直接用首页快照里的 `profile`。

## 2. 引用 v2

### 2.1 用户引用 `POST /v1/messages` 的 `quote` 字段

在原有请求体上新增可选字段 `quote`：

```json
{
  "client_message_id": "m-1735545600000",
  "content": "这句我不太同意",
  "quote": {
    "source_message_id": "3f2c0d8e9b7a4c1d8e2f3a4b5c6d7e8f",
    "text": "明天一定会下雨。",
    "start": 12,
    "end": 20
  }
}
```

| 字段 | 规则 |
| --- | --- |
| `source_message_id` | 32 位小写十六进制。必须是现存、未删除的消息，助手或用户的都可以 |
| `text` | 1–4096 个字符，不能全是空白 |
| `start`、`end` | 整数，`0 ≤ start < end`，UTF-16 码元 |

服务端校验：

1. 先看原文 `content[start:end]` 是否**逐字**等于 `text`。相等就原样保存。
2. 不相等时，在原文里查找 `text` 的所有出现位置。找到就取离请求 `start` 最近的一处，**改正**偏移后保存。
3. 找不到返回 `422 quote_mismatch`，消息不入库。客户端保留草稿并提示用户确认引用。不要把隐藏心声或整段原文自动加入重试。

- 保存的是完整 `text`。进入模型提示词时只放前 300 个字符，超出部分以 `…` 结尾。只有本轮的引用进入提示词，历史消息的引用不重复注入。
- `reply_to` 仍然兼容。带了 `quote` 而没带 `reply_to` 时，服务端自动把 `reply_to` 设成 `source_message_id`。两者都带且不同，返回 `422 invalid_input`。只带 `reply_to` 的旧请求行为不变（整条引用，提示词里放前 2048 字）。
- **幂等重放**：同一 `client_message_id` 重发时，`quote` 的 `source_message_id` 和 `text` 必须与首次一致，否则 `409 message_conflict`。偏移不参与比较，因为服务端可能改正过。
- **编辑**（带 `replace` 的请求）：请求体**省略** `quote` 键时继承被替换消息的引用；显式写 `"quote": null` 表示去掉引用；写新的 `quote` 表示换成新引用。
- 受理回执（202/200）新增 `quote` 字段，是服务端实际保存的引用（可能改正过偏移），没有引用时为 `null`。

### 2.2 消息上的 `quote`

`GET /v1/messages`、`POST /v1/messages/search`、SSE `message.created`/`message.updated` 里的消息对象，在有引用时多带：

```json
"quote": {
  "source_message_id": "3f2c0d8e9b7a4c1d8e2f3a4b5c6d7e8f",
  "text": "明天一定会下雨。",
  "start": 12,
  "end": 20,
  "source_role": "assistant",
  "source_deleted": false
}
```

- 用户消息和助手消息都可能带 `quote`。用户消息的引用来自 2.1；助手消息的引用来自 2.3，`source_role` 总是 `user`。
- `source_deleted` 为 `true` 时原消息已删除。`text` 是引用时的快照，仍可显示，客户端提示"原消息已删除"即可，不要跳转。
- 整轮被删除时，该轮消息自己的引用快照也一起清除。

### 2.3 助手引用用户

模型可以在回复**最开头**写一次 `<quote>用户原话中的一句</quote>`。服务端负责识别、核对和拆分，客户端不需要解析标签。

- 服务端只在回复开头（允许前导空白）识别标签。开头不是 `<` 时立即放行，没有额外延迟。开头像标签时最多缓冲 200 个字符或 1.5 秒（按收到分片的时间判断），等到 `</quote>` 再决定。超过上限或标签没闭合时，去掉开头的 `<quote>`，其余文字照常显示。
- 核对范围：仍在未摘要上下文里的最近 10 条用户消息（含本轮），已删除的除外。先逐字匹配，再做规范化匹配（全角半角统一、忽略大小写、忽略空白和标点）。多条消息都能匹配时取最近一条，同一条消息里取第一次出现。规范化后少于 2 个字符的引用直接丢弃。
- 核对通过后，`text` 是原消息里**真实的子串**（不是模型写的版本），`start`、`end` 是它在原文中的 UTF-16 偏移。
- 核对失败时静默丢掉标签和其中内容，回复正文照常显示。
- 标签之后紧跟的一个换行会被去掉。回复正文、`text.delta` 和历史里都不会出现 `<quote>` 标签，所以模型在后续轮次里也看不到自己用过这个标签。
- 生成中，服务端在第一段正文之前推送**临时事件**（无 `id`，每个 attempt 至多一次，重连后在补发正文前重新推送一次）：

```
event: quote
data: {"turn_id":"t7…","attempt_id":"a1…","source_message_id":"9e…","text":"我今天面试有点紧张","start":0,"end":9}
```

- 回复完成后，`message.created`（或改答时的 `message.updated`）里的助手消息带上 2.2 的 `quote` 字段，以持久事件为准。重新生成的新版本没有引用时，该字段消失。切回旧版本时恢复旧版本的引用。
- 提示：当前用户消息不少于 40 个字符时，服务端在这条消息前加一段格式提示：只在明确只回应其中某一句时才引用，必须逐字照抄，每次最多一处。提示不放进系统提示词，避免破坏缓存前缀；短消息不加。历史里的助手回复回放给模型前会去掉残留的 `<quote>`、`</quote>` 字样。

## 3. 工具调用记录

### 3.1 持久事件

工具调用会写两条持久事件（有 `id`，计入游标，断线可补拉）：

```
id: 120
event: tool.started
data: {"turn_id":"t7…","attempt_id":"g1…","tool_id":17,"name":"mcp.weather.forecast","label":"查天气","status":"started","started_at":"2026-12-30T08:00:01.120Z","duration_ms":null}

id: 121
event: tool.finished
data: {"turn_id":"t7…","attempt_id":"g1…","tool_id":17,"name":"mcp.weather.forecast","label":"查天气","status":"succeeded","started_at":"2026-12-30T08:00:01.120Z","duration_ms":842}
```

| 字段 | 说明 |
| --- | --- |
| `attempt_id` | 本次生成的首个推理编号（即 `turn.started` 的 `attempt_id`），重新生成时会变 |
| `tool_id` | 正整数，同一服务内唯一，用于把 started 和 finished 配对 |
| `name` | 工具名，见下表 |
| `label` | 简短中文说明，可以直接显示 |
| `status` | `started`、`succeeded`、`failed`、`unknown`。`unknown` 表示服务中断时调用还没有回执，后台核对出结果后会再发一条 `tool.finished` |
| `started_at` | UTC 时间 |
| `duration_ms` | 结束事件里是整数毫秒，开始事件里为 `null`。`unknown` 时也为 `null` |

| `name` | `label` |
| --- | --- |
| `mcp.weather.forecast` | 查天气 |
| `mcp.calendar.list` | 看日程 |
| `lab.notes.create` | 写便签 |
| `core.ask_user` | 提问 |
| 其他 | 使用工具 |

- 事件**不含**调用参数、工具结果和动作键。
- 补拉时事件内容按**当前**状态生成：例如中断时实时收到的是 `unknown`，之后补到回执，补拉同一条 `tool.finished` 会显示最终状态。迟到回执没有可靠耗时，`duration_ms` 为 `null`。客户端按 `tool_id` 取最后一次状态即可。
- 需要写入审批的工具（`lab.notes.create`）在主人做出决定**之后**才发 `tool.started`。拒绝或超时会连发 `tool.started` 和 `status=failed` 的 `tool.finished`。审批流程本身（`GET/POST /v1/turns/{id}/approval`）不变。
- 工具启用时生成中的中间文字仍然保密，聊天正文以最终消息事件为准。

### 3.2 消息上的 `tools`

助手消息在本版本用过工具时多带 `tools` 数组，按调用顺序排列。没有工具时不带这个字段。

```json
"tools": [
  {"tool_id": 17, "name": "mcp.weather.forecast", "label": "查天气", "status": "succeeded", "duration_ms": 842},
  {"tool_id": 18, "name": "mcp.calendar.list", "label": "看日程", "status": "succeeded", "duration_ms": 120}
]
```

客户端可以显示"用了 2 个工具"并展开列表。数组对应**当前选中版本**那次生成。切换版本后跟着变；0.9 之前生成的旧回复没有这个字段。`GET /v1/turns/{id}/activity` 的 `tools` 数组保持原样，每项新增 `tool_id`、`label`、`finished_at`、`duration_ms`。

### 3.3 主人查看本轮工具详情

Core 0.9.1 增加 `GET /v1/turns/{turn_id}/tools/{tool_id}`。只在主动展开具体工具时请求，使用助手消息的轮次 ID 和该项的整数 `tool_id`。响应为 `Cache-Control: no-store`。

```json
{"args":{"city":"杭州"},"result":"杭州午后有雨。"}
```

- 服务要求显式的主人绑定。令牌无效返回 401，其余设备返回 403。轮次、当前选中回复版本和工具编号必须同时匹配，已删除或不匹配返回 404。
- Core 进程内最多保留最近 128 条通过校验的成功调用详情，删除轮次时清除。进程重启或缓存淘汰后返回 `{"args":null,"result":null}`。此时仍能查看状态和耗时。不会为此重新调用工具。
- `core.ask_user` 从已保存的卡片读取问题与选项，结果为“已生成提问卡片”。用户的回答另随消息发送。详情接口不返回审批、审计或动作键，原有消息和事件没有新增工具参数或工具回执。
- 客户端显示的时长为各次工具执行时间之和，不包含模型推理。任何一项缺少耗时就省略总时长。

## 4. AI 提问卡片

模型可以调用 `core.ask_user` 工具问主人一个单选题。这个工具由 Core 自己处理，不经过网关工具目录，也不调用 MCP。OpenAI 和 Anthropic 适配器把工具名编码为 `core__ask_user`，向模型提供用途说明和参数 schema，收到调用后还原内部名称。

- 参数：`question` 为 1–200 个字符；`options` 为 2–4 个字符串，每个 1–40 个字符，去掉首尾空白后不能为空，也不能重复。不合规的调用让本轮失败（与其他非法工具调用一致）。
- 只在 Lune 设备发起的轮次里提供。来自 Telegram、QQ、微信的轮次不提供这个工具。主人可以在 `PUT /v1/controls` 的 `disabled_tools` 里加入 `core.ask_user` 关掉它，`GET /v1/controls/tools` 会列出它，`risk` 为 `local`。
- 模型调用后，本轮**立即结束**，不再继续推理。本轮正常发 `message.created` 和 `turn.completed`。助手消息的 `content` 是"开场文字 + 空行 + 问题"；模型没有写开场文字时就是问题本身。卡片上再显示选项即可，问题文字客户端可以只在气泡里显示一次。
- 只开了提问卡片、没有其他工具时，回复照常流式显示（`text.delta`）。同时开了读取类工具时，沿用"只显示最终一步"的规则：读取工具之前的中间文字不显示，提问之前的那段开场文字在完成时随消息一起出现。
- 账单：这一轮最后一次推理的 `stop` 是 `tool_use`，仍计入 `GET /v1/usage/latest`。

### 4.1 持久事件

```
id: 130
event: ask
data: {"turn_id":"t7…","attempt_id":"g1…","ask_id":"5b…","message_id":"9a…","question":"周末想去哪？","options":["海边","山里","在家"],"state":"open","choice":null}

id: 141
event: ask.updated
data: {"turn_id":"t7…","attempt_id":"g1…","ask_id":"5b…","message_id":"9a…","question":"周末想去哪？","options":["海边","山里","在家"],"state":"answered","choice":1}
```

- `ask_id` 为 32 位十六进制。`message_id` 是承载问题的助手消息。
- `state`：`open` 等待回答；`answered` 已回答（`choice` 为选项下标 0–3，用自由文字回答时为 `null`）；`dismissed` 主人关掉了卡片；`void` 作废（主人没理卡片直接发了别的消息、本轮被重新生成或删除）。
- `ask` 事件在 `message.created` 之后、`turn.completed` 之前写入。

### 4.2 快照与恢复

- 助手消息上多带 `ask` 字段：`{"ask_id","question","options","state","choice"}`，历史里也能看到问过什么、选了什么。
- `GET /v1/messages` 每页都带顶层字段 `open_ask`：当前仍为 `open` 的卡片（结构同 `ask` 事件的 data），没有时为 `null`。客户端重连或冷启动后用它恢复卡片。同一时间最多一张 `open` 卡片。

### 4.3 回答：`POST /v1/messages` 的 `ask_answer` 字段

```json
{
  "client_message_id": "m-1735545700000",
  "content": "B. 山里",
  "ask_answer": {"ask_id": "5b…", "choice": 1}
}
```

- `content` 是正常的用户消息正文，会显示在聊天里，规则与普通消息相同。点选项时建议发"字母. 选项文字"；自由回答时发用户输入的文字，`choice` 为 `null`。
- `choice` 为 0 到 `options.length - 1` 的整数或 `null`。
- 卡片必须仍是 `open`，否则返回 `409 ask_closed`。`ask_id` 不存在返回 `404 not_found`。不能和 `replace` 同时使用（`422 invalid_input`）。
- 成功后卡片变为 `answered`，发 `ask.updated`。下一轮提示词会告诉模型"你刚才问了什么、选项是什么、主人选了哪一项"。
- 不带 `ask_answer` 的普通消息入库时，当前 `open` 的卡片变为 `void`，发 `ask.updated`。下一轮提示词不提这张卡片。

### 4.4 关闭：`POST /v1/asks/{ask_id}/dismiss`

只限主人设备，无请求体。

- 成功返回 `{"ask_id":"5b…","state":"dismissed"}`，发 `ask.updated`，其他设备同步收起卡片。已经是 `dismissed` 时重复调用也返回 200。
- 卡片已是 `answered` 或 `void` 时返回 `409 ask_closed`。
- 关闭后，主人发的下一条消息的提示词里会多一段说明：主人看到了这个问题，但跳过了没有回答。

## 5. 语音转文字 `POST /v1/transcribe`

只限主人设备。请求体是**原始音频字节**，`Content-Type` 写音频类型。服务端调用网关里配置的 ASR 上游（腾讯云一句话识别或火山引擎豆包录音文件极速版），返回识别出的文字。

| 上传类型 | 要求 | hunyuan（腾讯） | doubao（火山） |
| --- | --- | --- | --- |
| `audio/ogg` | Ogg 封装的 Opus，单声道，建议 16 kHz、24 kbps | 支持 | 支持 |
| `audio/wav` | RIFF WAVE，PCM 16 位，单声道，16000 Hz | 支持 | 支持 |
| `audio/mp4` | MP4/M4A 封装的 AAC，单声道 | 支持 | 不支持 |

- **建议**：听写用 `MediaRecorder`（`OutputFormat.OGG` + `AudioEncoder.OPUS`，API 29+）录 Ogg Opus。通话模式用 `AudioRecord` 读 16 kHz PCM，加 44 字节 WAV 头后上传。`audio/x-wav`、`audio/m4a`、`audio/x-m4a` 分别按 `audio/wav`、`audio/mp4` 处理，带 `;codecs=…` 参数也可以。
- 实际可用的类型以 `GET /v1/bootstrap` 的 `transcribe.formats` 为准。
- 请求体上限 2 MiB（2097152 字节）。时长上限 60 秒，下限 0.2 秒。服务端从文件头读时长（WAV 按数据长度，Ogg 按最后一页的 granule，MP4 按 `mvhd`），读不出时长视为无效音频。
- 同一时间只处理一个请求，另一个请求进来返回 `429 asr_busy`。单次最多等 30 秒。
- 音频只在内存里处理，不写盘、不进日志、不进记忆、不入聊天记录。识别出的文字也不保存，客户端决定是否把它放进草稿或直接发送。
- [可选转写配置](../../deploy/systemd/README.md#可选的网关转写)要求明确绑定主人设备。
- 用量记账　每次调用在 Core 的 `transcriptions` 表记一笔（时长、上游、引擎、金额，不含音频和文字），并出现在 `GET /v1/usage/daily` 的 `asr_usage` 和 `pending.asr` 里。

成功：

```json
{"text": "明天早上八点叫我起床", "duration_ms": 3240, "provider": "hunyuan"}
```

- 没识别出内容时 `text` 为空字符串，仍返回 200。
- `duration_ms` 优先用供应商返回的时长，没有时用服务端从文件头读出的时长。

| 错误 | 可重试 | 含义 |
| --- | --- | --- |
| `413 audio_too_large` | 否 | 请求体超过 2 MiB |
| `415 unsupported_audio_format` | 否 | 类型不在 `transcribe.formats` 里 |
| `422 invalid_audio` | 否 | 文件头与类型不符，或者 WAV 不是 16 kHz 单声道 16 位 PCM，或者读不出时长 |
| `422 audio_too_long` | 否 | 超过 60 秒 |
| `422 audio_too_short` | 否 | 不足 0.2 秒 |
| `429 asr_busy` | 是 | 已有一个识别请求在处理 |
| `502 asr_failed` | 是 | 上游返回错误或无法解析 |
| `503 asr_unavailable` | 否 | 没有配置 ASR 上游 |
| `504 asr_timeout` | 是 | 上游 30 秒内没有返回 |

Telegram、QQ、微信的语音消息以后可以复用同一个内部函数 `cynthia.voice.transcribe()`，0.9 不接入渠道。

## 6. SSE 事件汇总（0.9 新增）

| 事件 | 持久（有 id） | data |
| --- | --- | --- |
| `profile.updated` | 否 | `{"revision"}` |
| `quote` | 否 | `{"turn_id","attempt_id","source_message_id","text","start","end"}` |
| `tool.started` | 是 | 见 3.1 |
| `tool.finished` | 是 | 见 3.1 |
| `ask` | 是 | 见 4.1 |
| `ask.updated` | 是 | 见 4.1 |

客户端遇到不认识的事件应忽略，并照常推进 `id`。

## 7. 新增错误码汇总

| HTTP | code | 场景 |
| --- | --- | --- |
| 409 | `profile_changed` | 1.2 |
| 413 | `image_too_large` | 1.3 |
| 415 | `unsupported_image_type` | 1.3 |
| 422 | `invalid_image` | 1.3 |
| 422 | `quote_mismatch` | 2.1 |
| 409 | `ask_closed` | 4.3、4.4 |
| 413 | `audio_too_large` | 5 |
| 415 | `unsupported_audio_format` | 5 |
| 422 | `invalid_audio`、`audio_too_long`、`audio_too_short` | 5 |
| 429 | `asr_busy` | 5 |
| 502 | `asr_failed` | 5 |
| 503 | `asr_unavailable` | 5 |
| 504 | `asr_timeout` | 5 |

## 8. 数据库迁移

只向前迁移，启动时自动执行，每步一个事务。0.8.2（`user_version=17`）的库可以直接升级。

| 版本 | 内容 |
| --- | --- |
| 18 | `profiles`：两行（assistant、user），名字、头像 JPEG、头像版本、更新时间；`deployment.profile_revision` |
| 19 | `quotes`：按（消息 ID，版本）保存引用快照 |
| 20 | `events.ref`；`tool_calls.finished_at` |
| 21 | `asks`：提问卡片及状态 |
| 22 | `transcriptions`：语音识别记账（不含音频和文字） |

回退：0.8 的代码拒绝打开 `user_version>17` 的库。回退前先停服务，用升级前的备份恢复（`gateway_lab.snapshot.copy_pair`），不要让旧代码打开新库。新增的表和列对旧数据没有改写。
