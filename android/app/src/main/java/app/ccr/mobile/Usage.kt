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

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.foundation.text.KeyboardOptions
import java.util.Locale

fun Obj.count(k: String) = num(k)?.let { "%,d".format(Locale.US, it.toLong()) } ?: "—"
fun Obj.pct(k: String, factor: Int = 100) = num(k)?.let { "%.1f%%".format(Locale.US, it * factor) } ?: "—"
fun Obj.cash() = num("cost")?.let { "¥%.2f".format(Locale.US, it) } ?: "—"

@Composable fun InfoLine(label: String, value: String) {
    Row(Modifier.fillMaxWidth().padding(vertical=6.dp), verticalAlignment=Alignment.CenterVertically) {
        Txt(label, 15, modifier=Modifier.weight(1f))
        Txt(value, 15, Muted)
    }
    DividerLine()
}

@Composable fun Meter(fraction: Double) {
    Box(Modifier.fillMaxWidth().height(9.dp).background(Rule, CircleShape)) {
        Spacer(Modifier.fillMaxWidth(fraction.toFloat().coerceIn(0f, 1f)).fillMaxHeight().background(Accent, CircleShape))
    }
}

@Composable fun Problem(s: CompanionState, path: String, fallback: String = "暂无记录") {
    val text = s.errors[path] ?: if (s.fetching[path] == true) "正在读取…" else fallback
    Txt(text, 14, Muted, Modifier.padding(vertical=12.dp))
}

@Composable fun UsageSheet(s: CompanionState) {
    val u = s.latest
    Txt("本轮用量", 20, strong=true)
    if (u == null) {
        Problem(s, "usage/latest", "当前回复没有用量回执")
    } else {
        Spacer(Modifier.height(14.dp))
        InfoLine("上下文", "${u.count("input")} / ${u.count("window_limit")}")
        Spacer(Modifier.height(9.dp))
        u.num("context_ratio")?.let { Meter(it) }
        val status = when {
            u.long("input") > s.high -> "偏高"
            u.long("input") < s.low -> "偏低"
            else -> "正常"
        }
        InfoLine("常用范围  ${s.low} – ${s.high}", u.pct("context_ratio") + " · " + status)
        InfoLine("输入", u.count("input"))
        InfoLine("输出", u.count("output"))
        InfoLine("缓存命中", u.count("cache_read") + " · " + u.pct("cache_ratio"))
        InfoLine("缓存写入", u.count("cache_write"))
        InfoLine("未缓存输入", u.count("uncached_input"))
        Heading("响应速度")
        for ((label, k) in listOf("输入速度" to "input_tok_s", "输出速度" to "output_tok_s",
            "首字延迟" to "first_delta_ms", "总耗时" to "elapsed_ms")) {
            InfoLine(label, u.num(k)?.let { if (k.endsWith("ms")) "%.2f s".format(Locale.US, it/1000)
                else "%.1f tok/s".format(Locale.US, it) } ?: "—")
        }
        if (u.str("model").isNotEmpty()) InfoLine("模型", u.str("model").take(32))
    }
    Entry("缓存监控", icon=Lucide.ChartLine) { s.go(Screen.CACHE) }
}

@Composable fun CachePage(s: CompanionState) {
    val stats = s.data("usage/daily")
    val today = stats.obj("today")
    if (today.isEmpty()) Problem(s,"usage/daily")
    else {
        Row(Modifier.padding(top=16.dp)) {
            Txt("今天", 19, modifier=Modifier.weight(1f), strong=true)
            Txt("05:00 起算", 14, Muted)
        }
        Row(Modifier.padding(vertical=12.dp), verticalAlignment=Alignment.CenterVertically) {
            Txt(today.cash(), 29, modifier=Modifier.weight(1f))
            Txt("命中率  " + today.pct("hit_rate", 1), 20, Accent)
        }
        Txt("${today.count("messages")} 条  ·  均价 ${today.str("avg_cost","—")} 元 / 条",14,Muted)
        Spacer(Modifier.height(14.dp))
        DividerLine()
        Row(Modifier.fillMaxWidth().padding(vertical=17.dp), horizontalArrangement=Arrangement.SpaceBetween) {
            listOf("缓存读" to "cache_read", "缓存写" to "cache_write", "未缓存输入" to "input", "输出" to "output")
                .forEach { (label,k) ->
                    Column {
                        Txt(label, 13, Muted)
                        Txt(today.count(k), 14)
                    }
                }
        }
        DividerLine()
        Heading("每小时")
        val hours = stats.rows("hourly_today")
        if (hours.isNotEmpty()) {
            val accent = Accent
            val max = hours.maxOf { it.num("cost") ?: 0.0 }.coerceAtLeast(.0001)
            Txt("柱形 · 花费       折线 · 缓存命中率", 13, Accent)
            val rule = Rule
            Canvas(Modifier.fillMaxWidth().height(150.dp).padding(vertical=12.dp)) {
                val step = size.width/24
                repeat(5) { i ->
                    drawLine(rule, Offset(0f,size.height*i/4), Offset(size.width,size.height*i/4), 1.dp.toPx())
                }
                var previous: Offset? = null
                hours.take(24).forEachIndexed { i,h ->
                    val height = ((h.num("cost") ?: 0.0)/max).toFloat().coerceIn(0f, 1f)*size.height
                    drawRect(accent.copy(alpha=.24f), Offset(step*(i+.16f),size.height-height),Size(step*.68f,height))
                    val point = h.num("hit_rate")?.let { Offset(step*(i+.5f),size.height*(1-it.toFloat()/100)) }
                    if (point != null) {
                        previous?.let { drawLine(accent,it,point,1.dp.toPx()) }
                        drawCircle(accent,2.5.dp.toPx(),point)
                    }
                    previous = point
                }
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement=Arrangement.SpaceBetween) {
                listOf("05","11","17","23","05").forEach { Txt(it,12,Muted) }
            }
        }
        var open by remember { mutableIntStateOf(0) }
        Heading("近 14 天")
        stats.rows("daily").forEachIndexed { index, day ->
            Entry(day.str("date"),day.cash(),hint="命中 ${day.pct("hit_rate", 1)}  ·  ${day.count("messages")} 条") {
                open = if (open == index) -1 else index
            }
            if (open == index) day.rows("models").forEach { m ->
                InfoLine(m.str("model"),"${m.count("messages")} 条   ${m.cash()}")
            }
        }
        val tasks = listOf("摘要" to "summary","心情" to "mood","主动决策" to "outreach","草稿" to "draft")
        if (tasks.any { stats.containsKey(it.second+"_usage") }) {
            Heading("今日后台费用")
            tasks.forEach { (label, k) ->
                val sub = stats.obj(k+"_usage")
                InfoLine(label, sub.obj("today").cash())
            }
        }
    }
    RecentCache(s)
    Heading("常用输入范围")
    var low by remember { mutableStateOf(s.low.toString()) }
    var high by remember { mutableStateOf(s.high.toString()) }
    Row(verticalAlignment=Alignment.CenterVertically) {
        OutlinedTextField(low,{ low=it.filter(Char::isDigit).take(8) },Modifier.weight(1f),singleLine=true,
            label={ Text("最低") }, keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Number))
        Spacer(Modifier.width(10.dp))
        OutlinedTextField(high,{ high=it.filter(Char::isDigit).take(8) },Modifier.weight(1f),singleLine=true,
            label={ Text("最高") },keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Number))
        TextButton(onClick={
            val a = low.toIntOrNull()
            val b = high.toIntOrNull()
            if (a == null || b == null || a > b) s.tell("请输入有效范围")
            else {
                s.low=a; s.high=b
                s.save("low",a); s.save("high",b)
                s.loadUsage()
                s.tell("范围已保存")
            }
        }) { Text("保存") }
    }
    Txt("超出常用范围时，在最新回复下标注偏高或偏低。",13,Muted,Modifier.padding(top=10.dp))
}
