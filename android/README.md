# CCR 安卓客户端

使用 Kotlin、Compose 和 OkHttp。包名 `app.ccr.mobile`，最低 Android 8.0。可与 Orange Chat 同时安装。首次启动进入离线演示，示例文本、价格和活动仅用于检查界面。演示中的回复来自本机固定规则。

## 在手机上试用

- 点洋桔梗那句话右上角的星标，可以在原位置展开和收起思考摘要。点左侧头像查看心情。点最新回复下的数字查看用量，左上角直接访问缓存监控。
- 底栏中间是生活。日记只读，目录支持在已载入的标题和预览中搜索。计划会显示待回看和已结束记录，取消时二次确认。主动联系仍处于演练状态。
- 右下角是设置。外观默认 17 sp 宋体、小头像、8 dp 气泡。字体、间距、主题和常用输入范围保存在本机。演示模式下对心情和模型开关的调整只保留到当前会话结束。
- 连接隔离副本时，点设置中的「网关连接」。内嵌地址示例为 `https://gateway.example.com/api/companion`。独立服务填写 HTTPS 根地址。客户端自动追加 `/v1`。输入专用设备凭证。测试只读取会话，点击「保存并进入聊天」后才会保存。
- 保存会替换本机的旧连接，清除本机凭证不会删除服务端数据。设备凭证用 Android Keystore 的 AES-GCM 密钥保护，地址作为附加认证数据。无明文 HTTP、跳转、第三方分析或聊天数据库。消息、草稿和日记只在进程内使用。仅在前台订阅事件流，回到前台用最新快照重新同步。重试同一条失败消息会复用请求编号，重启进程后失效。

## 能力边界

本版连接目标为兼容 [Core API](../docs/03-data-api.md) 的隔离网关。普通聊天供应商的密钥不适用。正式网关尚未部署这套接口。主人设备才可读取生活设置，日记与日报还依赖内嵌服务。修改网关生活设置会取消已有回看和草稿，关闭心情会清除心情记录，保存前有确认。

当前 Core 的正式消息快照不提供 `thinking_summary`，星标只在有摘要的消息旁出现。工具页显示最新一轮调用，记忆页显示写入状态。真实召回原文、工具授权管理、语音通话和附件上传尚未接通。缺少可信速度时显示「—」。通话或附件入口只提示能力限制。不会主动向平台发消息。

## 构建和验证

准备 JDK 17、Android SDK 37 和 Build Tools 36.0.0，配置 JAVA_HOME 与 ANDROID_HOME。使用仓库中的 Gradle Wrapper。在 android 目录运行以下命令。

```sh
./gradlew :app:assembleDebug :app:testDebugUnitTest
./gradlew :app:assemblePreview
python -B check_loopback.py
```

预览包在 `app/build/outputs/apk/preview/`。采用当前机器的本地调试证书，经过 R8 压缩，供隔离体验。证书不入库，后续覆盖安装需要同一签名。正式发布需另行确定私有签名方案。

ScreenTest 使用 Robolectric Android 14，420 × 933 dp、3 倍密度，结果写入 `app/build/reports/screens/`。它检查离线界面、星标展开后续消息位置、头像和用量面板、菜单与发送。测试窗口没有手机系统导航条和真实输入法。首次执行会获取 Robolectric 的 Android 运行库，离线环境可用 `-Drobolectric.dependency.dir=/path/to/local/jars` 指定缓存。

LoopbackTest 由 check_loopback.py 单独启用。需安装上层 requirements-dev.txt。它启动临时数据库和随机本机端口，测试专用拦截器把固定测试域名映射到回环服务。涵盖前台设备和第二个模拟渠道、提交重放、首字片段、最终消息、私有权限及分页。常规 Gradle 测试没有该环境变量时会跳过此项。

## 资源

界面头像和白花为独立生成的演示插画。正文使用 Noto Serif CJK SC 的常用字符子集，许可证随包放在 assets/NotoSerifCJK-LICENSE.txt。图标使用 Composables Lucide。项目不包含正式头像、私有配置和真实聊天。
