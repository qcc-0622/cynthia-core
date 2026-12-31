package app.ccr.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.*

fun Obj.choiceText(index: Int) = "${'A' + index}. ${strings("options")[index]}"

fun Obj.answerPayload(text: String): Obj = buildJsonObject {
    put("ask_id", str("ask_id"))
    val choice = strings("options").indices.firstOrNull { text == choiceText(it) }
    put("choice", choice?.let { JsonPrimitive(it) } ?: JsonNull)
}

fun List<Obj>.upsertTool(tool: Obj): List<Obj> {
    val index = indexOfFirst { it.long("tool_id") == tool.long("tool_id") }
    return if (index < 0) this + tool else toMutableList().apply { set(index, tool) }
}

@Composable fun ToolRows(tools: List<Obj>, live: Boolean = false) {
    if (tools.isEmpty()) return
    var expanded by remember(tools) { mutableStateOf(false) }
    Column(Modifier.padding(vertical=4.dp)) {
        if (!live) Txt("工具记录 · ${tools.size}  " + if (expanded) "⌃" else "⌄",13,Muted,
            Modifier.clickable { expanded = !expanded }.padding(vertical=6.dp))
        if (live || expanded) tools.forEach { tool ->
            val status = when (tool.str("status")) {
                "started" -> "进行中…"
                "succeeded" -> "已完成"
                "failed" -> "未成功"
                else -> "待确认"
            }
            val duration = tool.num("duration_ms")?.let { " · ${it.toLong()} ms" }.orEmpty()
            Txt(tool.str("label","使用工具") + " · " + status + duration,13,Muted)
        }
    }
}

@Composable fun Question(s: CompanionState, card: Obj) {
    if (card.isEmpty()) return
    val state = card.str("state")
    val open = state == "open" && s.openAsk.str("ask_id") == card.str("ask_id")
    val options = card.strings("options")
    if (!open) {
        val label = when (state) {
            "answered" -> card.num("choice")?.toInt()?.takeIf { it in options.indices }?.let {
                "已选 · " + card.choiceText(it)
            } ?: "已用文字回答"
            "dismissed" -> "已跳过"
            else -> "问题已结束"
        }
        Txt(label,13,Muted,Modifier.padding(top=5.dp))
        return
    }
    Column(Modifier.padding(top=6.dp),verticalArrangement=Arrangement.spacedBy(5.dp)) {
        options.indices.forEach { i ->
            Txt(card.choiceText(i),15,Accent,Modifier.fillMaxWidth()
                .border(1.dp,Rule,RoundedCornerShape(s.radius.dp))
                .clickable(enabled=s.canAct) { s.choose(card,i) }.padding(11.dp))
        }
        TextButton(enabled=s.canAct,onClick=s::dismissAsk) { Txt("跳过这个问题",13,Muted) }
    }
}
