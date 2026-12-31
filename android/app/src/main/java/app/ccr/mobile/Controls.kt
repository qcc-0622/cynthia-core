package app.ccr.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.composables.icons.lucide.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.math.BigDecimal

private val labels = linkedMapOf("day" to "每日总额", "month" to "每月总额", "summary" to "滚动摘要",
    "mood" to "心情分析", "outreach" to "联系判断", "draft" to "主动草稿")

private fun Long.money() = BigDecimal.valueOf(this,6).stripTrailingZeros().toPlainString()
private fun Obj.update(settings: Obj) = buildJsonObject {
    put("revision",long("revision"))
    put("settings",settings)
}

@Composable private fun Confirm(title:String, detail:String, close:()->Unit, action:()->Unit) {
    AlertDialog(onDismissRequest=close, title={ Text(title) }, text={ Text(detail) },
        confirmButton={TextButton(onClick={close();action()}){ Text("确认") }},
        dismissButton={TextButton(onClick=close){ Text("取消") }})
}

@Composable fun BudgetPage(s: CompanionState) {
    val data=s.data("controls")
    if (data.isEmpty()) { Problem(s,"controls"); return }
    var currency by remember { mutableStateOf("CNY") }
    val unit=if (currency=="CNY") "元" else "积分"
    var draft by remember(data.long("revision")) { mutableStateOf(data.obj("settings")) }
    var confirm by remember { mutableStateOf(false) }
    val usage=data.obj("usage").obj(currency)
    val limits=draft.obj(currency)
    Heading("后台调用")
    Toggle("限制后台花费",draft.yes("enabled")) {draft=draft.with("enabled",JsonPrimitive(it))}
    Toggle("额度紧张时允许换便宜模型",draft.yes("economy"),draft.yes("enabled")) {
        draft=draft.with("economy",JsonPrimitive(it))
    }
    Toggle("上游余额不足时暂停",draft.yes("balance_guard"),draft.yes("enabled")) {
        draft=draft.with("balance_guard",JsonPrimitive(it))
    }
    OptionsRow("计价单位",currency,listOf("CNY","credits")) { currency=it }
    InfoLine("今日已用（含预留）",usage.long("day").money()+" "+unit)
    InfoLine("本月已用（含预留）",usage.long("month").money()+" "+unit)
    InfoLine("未结算预留",usage.long("held").money()+" "+unit)
    if (data.yes("uncertain")) Txt("有未核实的费用，限额模式下已暂停后台调用。",14,Accent)
    for (item in data.rows("blocked")) {
        val reason=when(item.str("reason")) {
            "limit" -> "额度不足"
            "balance" -> "余额不足或未知"
            "unknown_price" -> "单次费用上限未知"
            else -> "有待核实账单"
        }
        InfoLine(labels[item.str("purpose")].orEmpty(),reason)
    }
    Heading("总额与分项日限额")
    val fields = remember(currency,data.long("revision")) {
        mutableStateMapOf<String,String>().apply { labels.keys.forEach { put(it,limits.long(it).money()) } }
    }
    labels.forEach { (name,label) ->
        OutlinedTextField(fields[name].orEmpty(),{ text ->
            if (Regex("[0-9]{0,7}([.][0-9]{0,6})?").matches(text)) {
                fields[name]=text
                val amount=text.toBigDecimalOrNull()?.movePointRight(6)?.toLong() ?: 0L
                draft=draft.with(currency,draft.obj(currency).with(name,JsonPrimitive(amount)))
            }
        },Modifier.fillMaxWidth().padding(top=9.dp),singleLine=true,label={Text(label+" · "+unit)},
            keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Decimal),
            supportingText={ Text("已用 "+usage.long(name).money()+" "+unit) })
    }
    Button(onClick={confirm=true},enabled=!s.controlling && fields.values.all {
        it.toBigDecimalOrNull()?.let { value -> value<=BigDecimal("1000000") }==true
    },modifier=Modifier.fillMaxWidth()) { Text("保存后台预算") }
    Heading("网关单次费用上限")
    val models=data.rows("routes").filter { it.str("unit")==currency }
    if(models.isEmpty()) Txt("此单位尚未配置上限",14,Muted)
    models.forEach { Entry(it.str("model"),it.long("amount").money()+" "+unit,hint=labels[it.str("purpose")].orEmpty()) }
    // Money consequences live in the confirmation instead of standing text on the page.
    if(confirm) Confirm("更新后台预算？",if(draft.yes("enabled")) "人民币与积分的设置将一起保存，下一次后台调用开始生效。" +
        "限额按北京时间零点结算，填 0 会暂停对应后台任务，未配置费用上限的模型也会暂停。前台聊天不受影响。"
        else "关闭后将不再按金额限制后台调用。",
        {confirm=false}) { s.control("controls",data.update(draft)) }
}

@Composable fun ToolControls(s: CompanionState) {
    val data=s.data("controls")
    val settings=data.obj("settings")
    val tools=s.data("controls/tools").rows("tools")
    Heading("聊天工具授权")
    if(tools.isEmpty()) Problem(s,"controls/tools","网关暂未配置可用工具")
    val disabled=settings.strings("disabled_tools").toSet()
    var pending by remember(data) { mutableStateOf<String?>(null) }
    tools.forEach { tool ->
        val name=tool.str("name")
        val text=when(name) {
            "mcp.weather.forecast" -> "天气预报"
            "mcp.calendar.list" -> "日历查询"
            "lab.notes.create" -> "沙箱笔记"
            "core.ask_user" -> "提问卡片"
            else -> name
        }
        val state=when {
            !tool.yes("available") -> "网关未授权或离线"
            tool.str("risk")=="write" -> "逐次审批"
            else -> ""
        }
        Toggle(if (state.isEmpty()) text else "$text · $state",name !in disabled,!s.controlling && data.isNotEmpty()) { pending=name }
    }
    pending?.let { name ->
        val off=name !in disabled
        Confirm(if(off) "停用工具？" else "允许使用工具？","$name\n影响所有渠道。已执行的调用不会撤回，网关仍会校验权限。",
            { pending=null }) {
            val names=if(off) disabled+name else disabled-name
            s.control("controls",data.update(settings.with("disabled_tools",JsonArray(names.map { JsonPrimitive(it) }))))
        }
    }
}

@Composable fun Approval(s: CompanionState) {
    val lifecycle=LocalLifecycleOwner.current
    val gate=s.api ?: return
    val turn=s.workingTurn.ifEmpty { return }
    val path="turns/$turn/approval"
    var request by remember(turn,s.workingAttempt) { mutableStateOf(empty) }
    LaunchedEffect(turn,s.workingAttempt,lifecycle) {
        lifecycle.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            try {
                while(isActive) {
                    request=gate.call(path).obj("pending")
                    delay(1200)
                }
            } catch(e:Exception) { ensureActive(); request=empty }
        }
    }
    val proposal=request
    if(proposal.isEmpty() || proposal.str("generation_id")!=s.workingAttempt) return
    fun decide(grant:Boolean) {
        request=empty
        s.control(path,buildJsonObject {
            put("approval_id",proposal.str("approval_id")); put("approve",grant)
        })
    }
    // Only the explicit buttons decide. A stray tap outside or a back gesture must not reject the write.
    AlertDialog(onDismissRequest={},title={Text("允许这一次写入？")},
        properties=androidx.compose.ui.window.DialogProperties(dismissOnClickOutside=false,dismissOnBackPress=false),
        text={Text(proposal.str("name")+"\n"+proposal.obj("args").str("text")+"\n超时将自动拒绝。")},
        confirmButton={TextButton(onClick={decide(true)},enabled=!s.controlling){Text("仅允许本次")}},
        dismissButton={TextButton(onClick={decide(false)},enabled=!s.controlling){Text("拒绝")}})
}

@Composable fun MemoryControls(s: CompanionState) {
    val state=s.data("memory")
    val recall=s.data("controls/recall")
    val last=s.lines.lastOrNull { !it.mine && !it.proactive }
    if(!s.demo && !state.yes("paused") && recall.str("turn_id")==last?.turn && recall.str("text").isNotBlank()) {
        Heading("本轮使用的记忆")
        Txt(recall.str("text"),15,Muted)
    }
    var choice by remember(last?.id, state) { mutableStateOf("") }
    if(state.isNotEmpty()) {
        Entry(if(state.yes("paused")) "恢复记忆" else "暂停记忆") {choice="pause"}
    }
    val activity=last?.let { s.data("turns/${it.turn}/activity") } ?: empty
    val memory=activity.obj("memory")
    if(memory.isNotEmpty()) {
        Entry("最近一轮",memory.str("state").readableWord())
        if(memory.str("state")=="pending") Entry("跳过本轮记忆写入") {choice="skip"}
    }
    val review=s.data("memory/review")
    if(review.rows("items").isNotEmpty()) {
        Heading("需核对的投递")
        Txt("这些记录可能已有旧版内容写入 Ombre，或暂时无法确认结果。",13,Muted)
        review.rows("items").forEach { row ->
            Entry("第 "+row.count("seq")+" 条 · 版本 "+row.count("version"),row.str("state").readableWord())
        }
    }
    if(choice=="pause") {
        val paused=state.yes("paused")
        Confirm(if(paused) "恢复记忆？" else "暂停记忆？",if(paused) "从新消息开始生效。" else "会取消待写入的记忆和相关后台任务，正在投递的内容可能已被接收，已投递内容不会删除。",
            {choice=""}) {s.control("memory",buildJsonObject {put("paused",!paused)})}
    }
    if(choice=="skip" && last!=null) Confirm("跳过这次写入？","已发出的请求无法撤回。",{choice=""}) {
        s.control("turns/${last.turn}/memory/skip",empty)
    }
}

@Composable fun RecentCache(s: CompanionState) {
    val rows=s.data("controls/cache").rows("items")
    if(rows.isEmpty()) return
    Heading("最近回复的缓存")
    var expanded by remember { mutableStateOf(false) }
    rows.take(if(expanded) 30 else 3).forEach { r ->
        val state=when {
            r.long("input")>s.high -> "偏高"
            r.long("input")<s.low -> "偏低"
            else -> ""
        }
        Entry("↑ "+r.count("input")+"   ↓ "+r.count("output")+"   "+state,r.pct("cache_ratio"),
            hint=r.str("model")+" · 缓存读取 "+r.count("cache_read"))
    }
    if(rows.size>3) TextButton(onClick={expanded=!expanded}) {Text(if(expanded) "收起" else "显示全部 "+rows.size+" 轮")}
}
