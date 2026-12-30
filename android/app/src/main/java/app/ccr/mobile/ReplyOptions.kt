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

@Composable fun ReplyOptions(s: CompanionState) {
    val line = s.answerTarget
    val path = "turns/${line?.turn}/answers"
    var selection by remember { mutableStateOf<Long?>(null) }
    var regenerate by remember { mutableStateOf(false) }
    Txt("最新回复",19,strong=true)
    if (line?.proactive == true) {
        Txt("这是一条主动来信。长按消息可以引用或删除。",14,Muted,Modifier.padding(vertical=14.dp))
    } else if (line == null || line != s.lines.lastOrNull() || !s.canAct) {
        Txt("回复更新中，请稍后重新查看。",14,Muted,Modifier.padding(vertical=14.dp))
    } else {
        Txt(line.present(s.thoughtTag).preview,15,Muted,Modifier.padding(vertical=13.dp),lines=4)
        val answers = s.versions
        Entry(if (s.retrying) "重试上次请求" else "重新生成", icon=Lucide.RotateCcw) { regenerate=true }
        if (answers.size > 1) {
            Heading("回复版本")
            Txt("选择旧版本会更新共享对话，不会再次请求模型。",13,Muted)
            answers.asReversed().forEach { row ->
                val number = row.long("version")
                val selected = number == line.version
                Column(Modifier.fillMaxWidth().clickable(enabled=!selected) { selection=number }
                    .padding(vertical=13.dp)) {
                    Txt("第 $number 版"+if(selected)"  ·  当前" else "   ›",14,Accent)
                    Txt(line.copy(body=row.str("content")).present(s.thoughtTag).preview,15,modifier=Modifier.padding(top=4.dp))
                }
                DividerLine()
            }
        } else if (s.errors.containsKey(path)) Problem(s,path)
        if (selection != null || regenerate) {
            val close = { selection=null; regenerate=false }
            AlertDialog(onDismissRequest=close, title={Text(if(regenerate)"重新生成回复？" else "使用第 $selection 版？")},
                text={Text(when {
                    s.demo -> "仅修改本次演示。"
                    regenerate -> "这会重新调用网关模型，可能产生费用。原回复保留在版本列表中。"
                    else -> "所有渠道将看到这个版本。网关不会再调用模型。"
                })},
                confirmButton={TextButton(onClick={s.answer(line,selection);close()}) {Text("确认")}},
                dismissButton={TextButton(onClick=close) {Text("取消")}})
        }
    }
    Entry("搜索聊天记录",icon=Lucide.Search) { s.sheet=Sheet.SEARCH }
    Entry("对话设置",icon=Lucide.Settings) {s.go(Screen.SETTINGS)}
    Entry("网关连接",if(s.demo)"离线演示" else "已配对",Lucide.Server) {s.go(Screen.CONNECT)}
}
