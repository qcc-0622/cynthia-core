package app.ccr.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.*
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.draw.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.*
import androidx.compose.ui.text.style.*
import androidx.compose.ui.unit.*
import com.composables.icons.lucide.*
import kotlinx.serialization.json.*

@Composable fun LifePreferences(s: CompanionState, page: Screen) {
    val cfg = s.settings
    val out = s.outreach
    val mood = s.mood
    val channels = s.data("life/channels")
    val models = s.data("life/models")
    var change by remember { mutableStateOf<Obj?>(null) }
    var basedOn by remember { mutableLongStateOf(0L) }
    fun propose(next: Obj) {
        if (next == cfg || s.saving) return
        if (s.demo) s.change(next)
        else {
            basedOn=s.data("life/settings").long("revision")
            change=next
        }
    }
    fun update(k: String, value: JsonElement) = propose(cfg.with(k,value))
    fun contact(k: String, value: JsonElement) = update("outreach",out.with(k,value))
    if (page == Screen.MOOD) {
        Row(Modifier.fillMaxWidth().padding(top=14.dp),verticalAlignment=Alignment.CenterVertically) {
            Art(0, Modifier.size(74.dp))
            Column(Modifier.padding(start=18.dp)) {
                Txt(mood.str("label","尚无记录"),22,strong=true)
                Txt("此刻的心情",14,Muted)
            }
        }
        if (mood.isEmpty()) Problem(s,"life/mood")
        else {
            Heading("此刻的情绪")
            val emotions = mood.obj("emotions")
            emotions.keys.sortedByDescending { emotions.num(it) }.forEach { InfoLine(it,emotions.pct(it)) }
            Heading("心情变化")
            val pad = mood.obj("instant")
            mapOf("pleasure" to "愉悦度","arousal" to "唤醒度","dominance" to "支配度").forEach { (k,name) ->
                InfoLine(name,pad.num(k)?.let { "%+.2f".format(it) } ?: "—")
            }
        }
    }
    if (cfg.isEmpty()) { Problem(s,"life/settings","未开启生活服务");return }
    if (s.saving) LinearProgressIndicator(Modifier.fillMaxWidth())
    when (page) {
        Screen.MOOD -> {
            Heading("心情设置")
            Entry("心情模型",cfg.str("mood_model","规则")) { s.go(Screen.MODELS) }
            Toggle("聊天后更新",cfg.yes("mood_enabled")) {
                var next = cfg.with("mood_enabled",JsonPrimitive(it))
                if (!it) next=next.with("wake_enabled",JsonPrimitive(false))
                propose(next)
            }
            Toggle("显示明显变化",cfg.yes("show_notes")) {update("show_notes",JsonPrimitive(it))}
            OptionsRow("变化阈值",cfg.str("note_threshold"),listOf("0.1","0.2","0.25","0.4","0.6")) {
                update("note_threshold",JsonPrimitive(it.toDouble()))
            }
            Entry("主动与唤醒", icon=Lucide.Bell) {s.go(Screen.WAKE)}
        }
        Screen.WAKE -> {
            Toggle("暂停所有唤醒",cfg.yes("paused")) {update("paused",JsonPrimitive(it))}
            Heading("心情唤醒")
            Toggle("根据驱动力唤醒",cfg.yes("wake_enabled"),cfg.yes("mood_enabled")) {update("wake_enabled",JsonPrimitive(it))}
            if (!cfg.yes("mood_enabled")) Entry("需先开启心情更新") {s.go(Screen.MOOD)}
            var threshold by remember(cfg) { mutableFloatStateOf(cfg.num("drive_threshold")?.toFloat() ?: .7f) }
            InfoLine("驱动力阈值","%d%%".format(kotlin.math.round(threshold*100).toInt()))
            Slider(threshold,{threshold=it},valueRange=.30f.. .95f,steps=12,onValueChangeFinished={
                update("drive_threshold",JsonPrimitive(kotlin.math.round(threshold*100).toInt()/100.0))
                threshold=cfg.num("drive_threshold")?.toFloat() ?: .7f
            })
            listOf("check_minutes" to "检查间隔","gap_minutes" to "最短间隔","daily_cap" to "每日上限").forEach { (k, title) ->
                val suffix = if(k=="daily_cap") " 次" else " 分钟"
                val options = when(k) {
                    "check_minutes" -> listOf(10,15,30,60,90,120)
                    "gap_minutes" -> listOf(30,60,120,180,240)
                    else -> (0..12).toList()
                }
                OptionsRow(title,cfg.str(k)+suffix,options.map { "$it$suffix" }) {
                    update(k,JsonPrimitive(it.substringBefore(" ").toInt()))
                }
            }
            Heading("主动存续")
            Toggle("定时醒来",cfg.yes("keepalive_enabled")) {update("keepalive_enabled",JsonPrimitive(it))}
            OptionsRow("随机间隔","${cfg.str("min_minutes")}–${cfg.str("max_minutes")} 分钟",
                listOf("15–30 分钟","30–90 分钟","60–120 分钟","120–240 分钟")) {
                val (a,b) = it.substringBefore(" ").split('–')
                propose(cfg.with("min_minutes",JsonPrimitive(a.toInt())).with("max_minutes",JsonPrimitive(b.toInt())))
            }
            OptionsRow("聊天后暂停",cfg.str("after_chat_minutes")+" 分钟",listOf("15 分钟","30 分钟","60 分钟","120 分钟")) {
                update("after_chat_minutes",JsonPrimitive(it.substringBefore(" ").toInt()))
            }
            fun time(k: String) = "%02d:%02d".format(cfg.long(k)/60,cfg.long(k)%60)
            OptionsRow("静默时段",time("quiet_start")+" – "+time("quiet_end"),
                listOf("23:00 – 08:00","00:00 – 08:00","01:00 – 08:00","01:00 – 09:00")) {
                val (start,end) = it.split(" – ").map { v -> v.take(2).toInt()*60 }
                propose(cfg.with("quiet_start",JsonPrimitive(start)).with("quiet_end",JsonPrimitive(end)))
            }
            Entry("联系渠道",if (out.strings("channels").isEmpty()) "未启用" else "由他决定") {s.go(Screen.CHANNELS)}
            Entry("主动联系记录") {s.go(Screen.CONTACT)}
        }
        Screen.CHANNELS -> {
            Heading("由他决定")
            Txt("每次只选一个可用渠道，也可以等待。未允许发送的渠道只做演练。",15,Muted)
            if (channels.isEmpty()) Problem(s,"life/channels")
            if (out.str("model").isBlank()) Entry("先选择主动决策模型") { s.go(Screen.MODELS) }
            Heading("可选渠道")
            val chosen = out.strings("channels")
            val deliver = out.strings("deliver")
            val routes = channels.strings("delivery")
            fun names(values: List<String>) = JsonArray(values.map { JsonPrimitive(it) })
            listOf("cynthia","telegram","qq","wechat").forEach { name ->
                val connected = name in channels.strings("available")
                Toggle(channel(name) + if(connected) "" else "   ·  未连接",name in chosen,
                    name in chosen || (connected && out.str("model").isNotBlank())) {
                    val list = if (it) chosen + name else chosen - name
                    val next = out.with("channels",names(list))
                    update("outreach",if (name in deliver && !it) next.with("deliver",names(deliver-name)) else next)
                }
            }
            Heading("允许主动发送")
            if (routes.isEmpty()) Txt("网关尚未开启发送，仅生成草稿。",14,Muted)
            else {
                if (s.demo) Txt("本机演示，不会发送消息。",14,Muted)
                if (out.str("draft_model").isBlank()) Entry("先选择主动草稿模型") { s.go(Screen.MODELS) }
                routes.forEach { name ->
                    Toggle(channel(name),name in deliver,name in deliver ||
                        (name in chosen && name in channels.strings("available") && out.str("draft_model").isNotBlank())) {
                        contact("deliver", names(if (it) deliver+name else deliver-name))
                    }
                }
            }
            Heading("隐私")
            Entry("私密内容",out.strings("private_channels").joinToString("、") { channel(it) }.ifBlank { "无" },Lucide.Lock)
            Toggle("允许稍后回看",out.yes("planning")) {contact("planning",JsonPrimitive(it))}
            Txt("收到新消息后，原计划自动取消。",13,Muted,Modifier.padding(vertical=14.dp))
            Entry("主动联系记录",icon=Lucide.History) {s.go(Screen.CONTACT)}
        }
        Screen.MODELS -> {
            Heading("聊天模型")
            Entry("主聊天",models.str("chat_model","网关指定"),Lucide.MessageCircle)
            if (models.isEmpty()) Problem(s,"life/models")
            Heading("后台任务")
            Txt("每项单独选择。可用模型由网关提供。",14,Muted,Modifier.padding(bottom=10.dp))
            OptionsRow("心情分析",cfg.str("mood_model","规则"), listOf("规则")+models.strings("models")) {
                update("mood_model",if(it=="规则") JsonNull else JsonPrimitive(it))
            }
            if (channels.isEmpty()) Problem(s,"life/channels")
            else {
                OptionsRow("主动决策",out.str("model","停用"),listOf("停用")+channels.strings("models")) {
                    if (it=="停用") update("outreach", out.with("channels",JsonArray(emptyList())).with("model",JsonNull).with("deliver",JsonArray(emptyList())))
                    else contact("model", JsonPrimitive(it))
                }
                OptionsRow("主动草稿",out.str("draft_model","停用"),listOf("停用")+channels.strings("draft_models")) {
                    if (it=="停用") update("outreach",out.with("draft_model",JsonNull).with("deliver",JsonArray(emptyList())))
                    else contact("draft_model",JsonPrimitive(it))
                }
            }
            Heading("滚动摘要")
            Entry("摘要池","网关轮询",Lucide.Layers,"由网关选择可用上游。")
        }
        else -> Unit
    }
    change?.let { next ->
        val allow = next.obj("outreach").strings("deliver") - out.strings("deliver").toSet()
        val disable = cfg.yes("mood_enabled") && !next.yes("mood_enabled")
        AlertDialog(onDismissRequest={change=null},title={Text("更新网关设置？")},text={
            Text((if (allow.isEmpty()) "" else "允许他主动发送到 " + allow.joinToString("、") { channel(it) } +
                "。消息会进入共享对话，已发出的消息无法通过关闭开关撤回。") +
                (if (disable) "关闭心情会清除已有心情记录，并关闭心情唤醒。" else "")+
                "变更将使现有草稿和回看计划失效。启用模型任务可能产生费用。")
        }, confirmButton={TextButton(onClick={
            if (basedOn==s.data("life/settings").long("revision")) s.change(next) else s.tell("设置已刷新，请重新选择")
            change=null
        }){Text("保存")}},dismissButton={TextButton(onClick={change=null}){Text("取消")}})
    }
}
