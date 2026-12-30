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

import java.time.*
import java.time.format.DateTimeFormatter
import java.util.Locale
import androidx.compose.foundation.text.selection.SelectionContainer

private val beijing = ZoneId.of("Asia/Shanghai")
fun Obj.whenText(key: String, format: String="MM/dd  HH:mm") = num(key)?.let {
    Instant.ofEpochSecond(it.toLong()).atZone(beijing).format(DateTimeFormatter.ofPattern(format))
} ?: "—"
private val words = mapOf(
    "budget_blocked" to "后台预算不足或费用未知", "calendar" to "查看日程", "todo" to "查看待办", "review" to "回看近况", "memory" to "查看记忆",
    "diary" to "回看日记", "pending" to "待回看", "claimed" to "处理中", "completed" to "已完成",
    "cancelled" to "已取消", "expired" to "已过期", "skipped" to "已跳过", "wait" to "选择等待",
    "contact" to "考虑联系", "reviewing" to "正在查看", "keepalive" to "主动存续", "mood" to "心情唤醒",
    "quiet_hours" to "静默时段", "recent_chat" to "刚聊过天", "cooldown" to "仍在冷却中",
    "review_tasks" to "查看待办", "busy" to "仍在对话中", "below_threshold" to "尚未达到阈值",
    "daily_cap" to "已达当日上限", "no_contact" to "还没有对话", "no_mood" to "还没有心情记录",
    "requested_space" to "暂时不打扰", "analysis_pending" to "等待心情分析", "consider_contact" to "考虑联系",
    "awaiting_contact" to "等待新消息", "proposed" to "已提出建议"
)
fun String.readableWord() = words[this] ?: this
fun channel(id: String) = mapOf("cynthia" to "Lune", "telegram" to "Telegram", "qq" to "QQ", "wechat" to "微信")[id] ?: id

@Composable fun LifeTabs(s: CompanionState, current: Screen) {
    val date = if (s.demo) LocalDate.of(2026,6,14) else LocalDate.now(beijing)
    Row(Modifier.padding(vertical=14.dp), verticalAlignment=Alignment.CenterVertically) {
        Txt("${date.monthValue} 月 ${date.dayOfMonth} 日", 24, strong=true)
        Txt(date.format(DateTimeFormatter.ofPattern("EEEE", Locale.ENGLISH)),16,Accent,
            Modifier.padding(start=14.dp),italic=true)
    }
    Row(Modifier.fillMaxWidth().border(.7.dp,Rule,CircleShape).padding(3.dp)
        .movingSelection(lifeTabs.indexOf(current),lifeTabs.size)) {
        lifeTabs.forEachIndexed { i, page ->
            Box(Modifier.weight(1f).height(34.dp).clip(CircleShape)
                .clickable { s.go(page) },
                Alignment.Center) { Txt(listOf("今天","日记","足迹","计划")[i]) }
        }
    }
    Spacer(Modifier.height(17.dp))
}
private fun CompanionState.read(entry: Obj) {
    article="diary/"+entry.long("id")
    go(Screen.DIARY)
}
@Composable fun LifePage(s: CompanionState, page: Screen) {
    val entries = s.data("diary").rows("entries")
    val initiative = s.data("life/initiative")
    val plans = initiative.rows("plans")
    val checks = s.data("life/checks").rows("items")
    when (page) {
        Screen.TODAY -> {
            val item = entries.firstOrNull()
            Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
                .background(Blush.copy(alpha=.54f)).clickable {
                    if (item != null) s.read(item) else s.go(Screen.JOURNAL)
                }) {
                Art(2, Modifier.align(Alignment.BottomEnd).size(155.dp).alpha(.84f))
                Column(Modifier.fillMaxWidth(.69f).padding(16.dp)) {
                    Txt("此刻心情  ·  "+s.mood.str("label","未更新"),14,Muted,Modifier.clickable { s.sheet=Sheet.MOOD })
                    if (item != null) {
                        Txt(item.str("title"),22,modifier=Modifier.padding(vertical=10.dp),strong=true,lines=2)
                        Txt(item.str("preview"),15,lines=3)
                    } else Problem(s,"diary","还没有日记")
                    Txt("读日记  ›",15,Accent,Modifier.padding(top=15.dp))
                }
            }
            Entry("健康与睡眠","本机",Lucide.Heart) { s.go(Screen.HEALTH) }
            Entry(if (s.demo) "今天的足迹" else "最近检查", "全部") { s.go(Screen.LOG) }
            Footsteps(s,checks.take(3))
            Entry("接下来","全部计划") { s.go(Screen.PLANS) }
            val plan = plans.firstOrNull { it.str("state") in setOf("pending","claimed") }
            if (plan == null) Problem(s,"life/initiative","暂时没有回看计划")
            else Entry(plan.str("task").readableWord(), plan.whenText("due"),Lucide.Clock) { s.go(Screen.PLANS) }
            Entry("主动联系记录", icon=Lucide.Send) { s.go(Screen.CONTACT) }
        }
        Screen.JOURNAL -> {
            var search by remember { mutableStateOf("") }
            OutlinedTextField(search,{search=it},Modifier.fillMaxWidth(),singleLine=true,
                placeholder={Text("搜索已加载的网关日记")},leadingIcon={Icon(Lucide.Search,null)},shape=CircleShape)
            val found = entries.filter { (it.str("title")+it.str("preview")).contains(search, true) }
            if (found.isEmpty()) Problem(s,"diary","没有匹配的日记")
            found.forEachIndexed { i, item ->
                Row(Modifier.fillMaxWidth().clickable { s.read(item) }.padding(vertical=15.dp),
                    verticalAlignment=Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Txt(item.str("title"),18,strong=true)
                        Txt(item.str("created_at").take(10),13,Muted)
                        Txt(item.str("preview"),15,modifier=Modifier.padding(top=6.dp),lines=2)
                    }
                    if (i == 0) Art(2,Modifier.size(88.dp))
                }
                DividerLine()
            }
            if (entries.size < s.data("diary").long("total")) {
                TextButton(onClick={s.moreDiary()}) { Text("加载更早的日记") }
            }
        }
        Screen.DIARY -> {
            val entry = s.data(s.article)
            if (entry.isEmpty()) Problem(s,s.article)
            else {
                Txt(entry.str("created_at").take(16),16,Muted,Modifier.padding(top=14.dp))
                Txt(entry.str("title"),25,modifier=Modifier.padding(vertical=10.dp),strong=true)
                Txt("来自网关 · 只读   "+entry.str("mood"),14,Muted,Modifier.padding(bottom=17.dp))
                DividerLine()
                SelectionContainer {
                    Text(entry.str("content"),Modifier.padding(top=20.dp),color=Ink,
                        fontSize=s.size.sp,lineHeight=(s.size*1.82f).sp)
                }
                Column(Modifier.fillMaxWidth(),horizontalAlignment=Alignment.End) {
                    Txt(entry.str("author"),17,Accent,Modifier.padding(top=18.dp),italic=true)
                    Art(3,Modifier.size(205.dp))
                }
                Entry("日记目录",icon=Lucide.BookOpen) { s.go(Screen.JOURNAL) }
            }
        }
        Screen.LOG -> {
            Txt(if (s.demo) "今天的足迹" else "网关唤醒记录",19,strong=true)
            Footsteps(s,checks)
        }
        Screen.PLANS -> {
            var confirmation by remember { mutableStateOf<Long?>(null) }
            Txt("回看计划",19,strong=true)
            if (plans.isEmpty()) Problem(s,"life/initiative","还没有回看计划")
            plans.forEach { item ->
                val active = item.str("state") in setOf("pending","claimed")
                if (active) {
                    Column(Modifier.fillMaxWidth().padding(vertical=14.dp).background(Blush.copy(alpha=.55f),
                        RoundedCornerShape(12.dp)).padding(16.dp)) {
                        Txt(item.whenText("due")+"   ·   仅一次",17)
                        Txt(item.str("task").readableWord(),20,modifier=Modifier.padding(vertical=10.dp))
                        TextButton(onClick={confirmation=item.long("id")}) { Text("取消计划") }
                    }
                } else Entry(item.str("task").readableWord(),item.str("state").readableWord(),hint=item.whenText("due"))
            }
            Txt("收到新消息时，原计划会自动取消。",13,Muted,Modifier.padding(vertical=12.dp))
            Entry("主动联系记录",icon=Lucide.Send) { s.go(Screen.CONTACT) }
            confirmation?.let { id ->
                AlertDialog(onDismissRequest={confirmation=null},title={Text("取消这次回看？")},
                    confirmButton={TextButton(onClick={s.cancelPlan(id);confirmation=null}) {Text("取消计划")}},
                    dismissButton={TextButton(onClick={confirmation=null}) {Text("保留")}})
            }
        }
        Screen.CONTACT -> {
            Txt(if (s.outreach.strings("deliver").isEmpty() || s.demo) "仅自己可见  ·  演练中，不会外发" else "已允许主动来信  ·  仅展示未投递的草稿",14,Muted,Modifier.padding(vertical=14.dp))
            val drafts = initiative.rows("drafts")
            if (drafts.isEmpty()) Problem(s,"life/initiative","当前没有有效草稿")
            drafts.forEach {
                Column(Modifier.fillMaxWidth().padding(bottom=8.dp).background(Blush.copy(alpha=.5f),
                    RoundedCornerShape(12.dp)).padding(18.dp)) {
                    InfoLine(channel(it.str("channel")),"未发送")
                    Txt(it.str("body"),17,modifier=Modifier.padding(vertical=12.dp))
                    Txt(if (s.demo) "草稿保留 24 小时" else "失效时间  "+it.whenText("expires"),13,Muted)
                }
            }
            Entry("联系渠道",icon=Lucide.Radio) { s.go(Screen.CHANNELS) }
            Heading("最近的决定")
            Footsteps(s,checks)
        }
        else -> Unit
    }
}

@Composable private fun Footsteps(s: CompanionState, rows: List<Obj>) {
    if (rows.isEmpty()) Problem(s,"life/checks")
    rows.forEach { item ->
        Row(Modifier.fillMaxWidth().padding(vertical=10.dp)) {
            Txt("○",13,Accent)
            Txt(item.whenText("at", if(s.demo) "HH:mm" else "MM/dd HH:mm"),14,Muted,Modifier.padding(horizontal=12.dp))
            Column {
                Txt(item.str("action",item.str("kind")).readableWord()+"  "+channel(item.str("channel")),16)
                val state = when (item.str("delivery")) {
                    "sent" -> "已送出"
                    "sending" -> "发送中"
                    "queued" -> "等待发送"
                    "failed" -> "发送失败"
                    "skipped" -> "已取消"
                    "unknown" -> "送达待核对，不会自动重发"
                    else -> item.str("reason").readableWord()
                }
                Txt(state,13,Muted)
            }
        }
    }
}
