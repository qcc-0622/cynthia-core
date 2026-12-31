package app.ccr.mobile

import androidx.compose.animation.*
import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.*
import com.composables.icons.lucide.*
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.*
import java.util.Locale

private fun duration(ms: Long) = if (ms < 1000) "$ms ms"
    else String.format(Locale.ROOT,"%.1f 秒",ms/1000.0)

internal fun toolSummary(tools: List<Obj>): String {
    val times = tools.mapNotNull { it.str("duration_ms").toLongOrNull()?.takeIf { ms -> ms >= 0 } }
    val elapsed = if (times.size == tools.size) " · " + duration(times.sum()) else ""
    val state = when {
        tools.any { it.str("status") == "failed" } -> " · 有失败"
        tools.any { it.str("status") == "unknown" } -> " · 待确认"
        else -> ""
    }
    return "使用了 ${tools.size} 个工具$state$elapsed"
}

private fun toolIcon(name: String) = when (name) {
    "mcp.weather.forecast" -> Lucide.Cloud
    "mcp.calendar.list" -> Lucide.Calendar
    "lab.notes.create" -> Lucide.Pencil
    "core.ask_user" -> Lucide.MessageCircle
    else -> Lucide.Box
}

@Composable private fun RunningTool(label: String) {
    val transition = rememberInfiniteTransition(label="工具调用")
    val phase by transition.animateFloat(0f,1f,
        infiniteRepeatable(tween(1450,easing=LinearEasing)),label="进行中")
    val width = with(androidx.compose.ui.platform.LocalDensity.current) { 90.dp.toPx() }
    val x = width * (phase*2-1)
    Text("正在$label…",style=TextStyle(fontSize=13.sp, lineHeight=20.sp, fontFamily=bodyFace,
        brush=Brush.horizontalGradient(listOf(Muted,Accent,Muted),startX=x,endX=x+width)))
}

@Composable private fun ToolStep(tool: Obj, selected: Boolean = false, toggle: (() -> Unit)? = null) {
    val label = tool.str("label","使用工具")
    val status = tool.str("status")
    val failed = status == "failed"
    val color = if (failed) MaterialTheme.colorScheme.error else if (selected) Accent else Muted
    val action = if (toggle == null) Modifier else Modifier
        .clickable(role=Role.Button,onClickLabel=if (selected) "收起工具详情 · $label" else "展开工具详情 · $label",onClick=toggle)
        .semantics { stateDescription=if (selected) "已展开" else "已收起" }
    Row(Modifier.fillMaxWidth().then(action).heightIn(min=if (toggle == null) 26.dp else 36.dp),
        verticalAlignment=Alignment.CenterVertically) {
        Icon(toolIcon(tool.str("name")),null,Modifier.size(15.dp),tint=color)
        Spacer(Modifier.width(8.dp))
        if (status == "started") {
            RunningTool(label)
        } else {
            val result = when (status) {
                "succeeded" -> "已完成"
                "failed" -> "未成功"
                else -> "待确认"
            }
            Txt("$label · $result",13,color,Modifier.weight(1f))
            if (status == "succeeded") Icon(Lucide.Check,null,Modifier.padding(end=5.dp).size(13.dp),tint=Accent)
            tool.str("duration_ms").toLongOrNull()?.let { Txt(duration(it),12,Muted) }
            if (toggle != null) {
                val angle by animateFloatAsState(if (selected) 90f else 0f,tween(165))
                Icon(Lucide.ChevronRight,null,Modifier.padding(start=6.dp).size(14.dp).rotate(angle),tint=Muted)
            }
        }
    }
}

@Composable fun LiveTools(tools: List<Obj>) {
    tools.forEach { tool -> key(tool.long("tool_id")) { ToolStep(tool) } }
}

@Composable fun ToolHistory(s: CompanionState, line: Line, expanded: Boolean, toggle: () -> Unit,
                            reveal: () -> Unit) {
    val tools = line.tools
    if (tools.isEmpty()) return
    val details = s.demo || s.features.yes("tool_details")
    val angle by animateFloatAsState(if (expanded) 90f else 0f,tween(190))
    Column(Modifier.padding(start=(s.avatars+8).dp,end=10.dp,bottom=4.dp).chip(s.painting)) {
        Row(Modifier.clickable(role=Role.Button,onClickLabel="工具记录",onClick=toggle)
            .semantics { stateDescription=if (expanded) "已展开" else "已收起" }
            .heightIn(min=31.dp),verticalAlignment=Alignment.CenterVertically) {
            Icon(Lucide.Layers,null,Modifier.size(14.dp),tint=Muted)
            Txt(toolSummary(tools),13,Muted,Modifier.weight(1f,fill=false).padding(horizontal=7.dp))
            Icon(Lucide.ChevronRight,null,Modifier.size(14.dp).rotate(angle),tint=Muted)
        }
        AnimatedVisibility(expanded,
            enter=expandVertically(tween(225),expandFrom=Alignment.Top)+fadeIn(tween(160)),
            exit=shrinkVertically(tween(165),shrinkTowards=Alignment.Top)+fadeOut(tween(110))) {
            var chosen by remember { mutableStateOf<Long?>(null) }
            Column(Modifier.padding(start=7.dp,end=5.dp,bottom=5.dp)) {
                tools.forEach { tool ->
                    val id = tool.long("tool_id")
                    key(id) {
                        val selected = chosen == id && details
                        ToolStep(tool,selected,if (!details || id <= 0) null else ({
                            chosen = if (selected) null else id
                            if (!selected) reveal()
                        }))
                        AnimatedVisibility(selected,
                            enter=expandVertically(tween(190))+fadeIn(tween(145)),
                            exit=shrinkVertically(tween(145))+fadeOut(tween(100))) {
                            ToolDetail(s,line.turn,tool,reveal)
                        }
                    }
                }
            }
        }
    }
}

@Composable private fun ToolDetail(s: CompanionState, turn: String, tool: Obj, reveal: () -> Unit) {
    val gate = s.api
    val id = tool.long("tool_id")
    var detail by remember { mutableStateOf<Obj?>(null) }
    var error by remember { mutableStateOf("") }
    LaunchedEffect(gate,turn,id) {
        try {
            detail = if (gate == null) tool.obj("demo_detail") else gate.toolDetail(turn,id)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            error = if (e is Status && e.code == 404) "这条记录已不可用" else e.readable()
        }
        reveal()
    }
    val data = detail
    SelectionContainer {
        Column(Modifier.fillMaxWidth().heightIn(max=210.dp).background(Card,RoundedCornerShape(8.dp))
            .verticalScroll(rememberScrollState()).padding(horizontal=12.dp,vertical=9.dp)) {
            when {
                error.isNotBlank() -> Txt(error,13,Muted)
                data == null -> Txt("读取中…",13,Muted)
                data.obj("args").isEmpty() -> Txt("本次调用未保留详情",13,Muted)
                else -> {
                    Txt("调用参数",12,Accent,strong=true)
                    Txt(data.obj("args").toString(),13,Ink)
                    Txt("返回结果",12,Accent,Modifier.padding(top=7.dp),strong=true)
                    Txt(data.str("result","未返回内容"),14,Ink)
                }
            }
        }
    }
}
