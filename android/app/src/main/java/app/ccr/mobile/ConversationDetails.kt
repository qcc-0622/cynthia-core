package app.ccr.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.*

fun Obj.choiceText(index: Int) = "${'A' + index}. ${strings("options")[index]}"

fun Obj.answerPayload(text: String): Obj =
    answerPayload(strings("options").indices.firstOrNull { text == choiceText(it) })

fun Obj.answerPayload(choice: Int?): Obj = buildJsonObject {
    put("ask_id", str("ask_id"))
    put("choice", choice?.let { JsonPrimitive(it) } ?: JsonNull)
}

fun List<Obj>.upsertTool(tool: Obj): List<Obj> {
    val index = indexOfFirst { it.long("tool_id") == tool.long("tool_id") }
    return if (index < 0) this + tool else toMutableList().apply { set(index, tool) }
}


// A reconnect can start after tool.started. Restore only this generation, not past retries.
internal fun Obj.runningTools(attempt: String): List<Obj> = rows("tools")
    .filter { attempt.isNotBlank() && it.str("generation_id") == attempt && it.long("tool_id") > 0 }
    .map { row ->
        val status = when (row.str("state")) {
            "in_flight" -> "started"
            "completed" -> "succeeded"
            "failed" -> "failed"
            else -> "unknown"
        }
        Obj(row.filterKeys { it in setOf("name","label","tool_id","duration_ms") }).text("status",status)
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
    if (s.foldedAskId == card.str("ask_id")) {
        Txt("继续回答",14,Accent,Modifier.clickable { s.foldedAskId = "" }.padding(vertical=8.dp))
    }
}
