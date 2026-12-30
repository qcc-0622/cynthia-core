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

import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.foundation.text.KeyboardOptions

@Composable fun MoodSheet(s: CompanionState) {
    val mood = s.mood
    Box(Modifier.fillMaxWidth()) {
        Art(2,Modifier.align(Alignment.TopEnd).size(94.dp).alpha(.56f))
        Column(Modifier.fillMaxWidth(.72f)) {
            Txt("此刻的心情",18)
            if (mood.isEmpty()) Problem(s,"life/mood","还没有心情记录")
            else {
                Txt(mood.str("label"),28,modifier=Modifier.padding(vertical=12.dp),strong=true)
                val reason = if (s.demo) "听到你说面试顺利，松了口气。" else mood.str("worry")
                if (reason.isNotBlank()) Txt(reason,s.size)
            }
        }
    }
    Heading("驱动力")
    mapOf("miss" to "想念","share" to "分享欲","care" to "牵挂","idle" to "闲").forEach { (k,name) ->
        val value = mood.obj("drives").num(k) ?: return@forEach
        Row(Modifier.fillMaxWidth().padding(vertical=9.dp),verticalAlignment=Alignment.CenterVertically) {
            Txt(name,modifier=Modifier.width(72.dp))
            Box(Modifier.weight(1f)) { Meter(value) }
            Txt("  ${(value*100).toInt()}%",15,Accent,Modifier.widthIn(min=52.dp))
        }
    }
    Entry("详细状态",icon=Lucide.Heart) {s.go(Screen.MOOD)}
}

@Composable fun Toggle(name: String, enabled: Boolean, canEdit: Boolean = true, set: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min=51.dp),verticalAlignment=Alignment.CenterVertically) {
        Txt(name, modifier=Modifier.weight(1f))
        Switch(checked=enabled,onCheckedChange=set,enabled=canEdit,modifier=Modifier.scale(.84f))
    }
    DividerLine()
}

@Composable fun OptionsRow(label: String, selected: String, options: List<String>, set: (String) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    Box {
        Entry(label,selected,action=if (options.isEmpty()) null else ({menu=true}))
        DropdownMenu(expanded=menu,onDismissRequest={menu=false}) {
            options.forEach { value ->
                DropdownMenuItem(text={Txt(value)},onClick={menu=false;set(value)})
            }
        }
    }
}

@Composable fun Preferences(s: CompanionState, page: Screen) {
    when(page) {
        Screen.SETTINGS -> {
            Box(Modifier.fillMaxWidth().clickable { s.go(Screen.MOOD) }) {
                Art(2,Modifier.align(Alignment.CenterEnd).size(105.dp).alpha(.58f))
                Row(Modifier.padding(vertical=14.dp),verticalAlignment=Alignment.CenterVertically) {
                    Art(0,Modifier.size(71.dp))
                    Column(Modifier.padding(start=16.dp)) {
                        Txt("Cynthia",24,strong=true)
                        Txt(s.mood.str("label","心情详情")+"  ›",15,Muted)
                    }
                }
            }
            Heading("对话与生活")
            Entry("模型设置",icon=Lucide.Settings) { s.go(Screen.MODELS) }
            Entry("心情设置",icon=Lucide.Heart) { s.go(Screen.MOOD) }
            Entry("主动与唤醒",icon=Lucide.Bell) { s.go(Screen.WAKE) }
            Entry("联系渠道",icon=Lucide.MessageCircle) { s.go(Screen.CHANNELS) }
            Heading("工具与服务")
            Entry("缓存监控",s.data("usage/daily").obj("today").pct("hit_rate",1),Lucide.Database) {s.go(Screen.CACHE)}
            Entry("后台预算",icon=Lucide.ChartLine) {s.go(Screen.BUDGET)}
            Entry("工具管理","MCP",Lucide.Box) {s.go(Screen.TOOLS)}
            Entry("长期记忆","Ombre",Lucide.Layers) {s.go(Screen.MEMORY)}
            Entry("网关连接",if (s.demo) "未连接" else "已配对",Lucide.Server) {s.go(Screen.CONNECT)}
            Heading("偏好设置")
            Entry("外观与字体","${s.size} sp",Lucide.ALargeSmall) {s.go(Screen.STYLE)}
            NotificationSettings(s)
            Txt("Lune  ${BuildConfig.VERSION_NAME}",13,Muted,Modifier.padding(vertical=17.dp))
        }
        Screen.HEALTH -> HealthPage(s)
        Screen.STYLE -> Appearance(s)
        Screen.BUDGET -> BudgetPage(s)
        Screen.TOOLS -> {
            ToolControls(s)
            Heading("网关 MCP")
            Txt("工具由网关执行。这里显示最新一轮的调用记录。",14,Muted)
            if (s.demo) {
                Entry("日记","只读",Lucide.BookOpen) { s.go(Screen.JOURNAL) }
                Entry("长期记忆","只读",Lucide.Brain) { s.go(Screen.MEMORY) }
                Entry("天气","只读",Lucide.Cloud)
                Entry("日历","只读",Lucide.Calendar)
            } else {
                val id = s.lines.lastOrNull { !it.mine && !it.proactive }?.turn
                val path = "turns/$id/activity"
                val tools = s.data(path).rows("tools")
                if (tools.isEmpty()) Problem(s,path,"本轮没有工具调用")
                tools.forEach { Entry(it.str("name"),it.str("state").readableWord(),Lucide.Box,it.str("created_at")) }
            }
        }
        Screen.MEMORY -> {
            Heading("Ombre")
            Txt("长期记忆由网关管理",15,Muted)
            if (s.demo) {
                Heading("最近一次召回")
                Txt("“她说过，白色洋桔梗开起来，像皱巴巴的信纸。”",17,modifier=Modifier
                    .background(Blush,RoundedCornerShape(12.dp)).padding(20.dp))
                Entry("查看关联对话", icon=Lucide.MessageCircle) {s.go(Screen.CHAT)}
            }
            val state = s.data("memory")
            if (state.isEmpty()) Problem(s,"memory")
            else {
                Entry("记忆写入",if(state.yes("paused")) "暂停中" else "允许")
                Entry("正在写入",state.count("in_flight"))
            }
            MemoryControls(s)
            Art(2,Modifier.size(155.dp))
        }
        else -> LifePreferences(s,page)
    }
}

@Composable private fun Appearance(s: CompanionState) {
    Column(Modifier.fillMaxWidth().padding(vertical=10.dp).background(Blush.copy(alpha=.45f),
        RoundedCornerShape(14.dp)).padding(14.dp),verticalArrangement=Arrangement.spacedBy(10.dp)) {
        Bubble(s,Line("u","",1,true,"我到家啦。",1),false) {}
        Bubble(s,Line("a","",2,false,"面试还顺利吗？",1),false) {}
    }
    ThoughtPreferences(s)
    Entry("主题色",listOf("藕粉","烟灰粉紫","雾紫","鼠尾草","燕麦","蓝灰")[s.tint])
    Row(Modifier.fillMaxWidth().padding(vertical=12.dp),horizontalArrangement=Arrangement.SpaceBetween) {
        palette.forEachIndexed { i,c ->
            Box(Modifier.size(39.dp).clip(CircleShape).background(c.copy(alpha=if (i==s.tint) .85f else .42f))
                .clickable {s.tint=i; s.save("tint",i)},Alignment.Center) {
                if (i==s.tint) Icon(Lucide.Check, "选中",tint=Color.White)
            }
        }
    }
    Toggle("宋体正文",s.serif) {s.serif=it;s.save("serif",if(it)1 else 0)}
    InfoLine("字号","${s.size} sp")
    Slider(s.size.toFloat(),{ s.size=kotlin.math.round(it).toInt() },valueRange=14f..23f,
        steps=8,onValueChangeFinished={s.save("size",s.size)})
    Heading("聊天布局")
    OptionsRow("头像大小","${s.avatars} dp",listOf("26 dp","30 dp","32 dp","36 dp","40 dp")) {
        s.avatars=it.substringBefore(" ").toInt();s.save("avatars",s.avatars)
    }
    OptionsRow("气泡圆角","${s.radius} dp",listOf("4 dp","6 dp","8 dp","12 dp","16 dp")) {
        s.radius=it.substringBefore(" ").toInt();s.save("radius",s.radius)
    }
    Toggle("紧凑间距",s.compact) { s.compact=it;s.save("compact",if(it)1 else 0) }
    Toggle("显示最新回复用量",s.displayUsage) { s.displayUsage=it;s.save("usage",if(it)1 else 0) }
}

@Composable private fun ThoughtPreferences(s: CompanionState) {
    var editing by remember { mutableStateOf(false) }
    Entry("手写思考标签",s.thoughtTag?.let { "<${it.name}>" } ?: "关闭",Lucide.Heart) { editing=true }
    if (!editing) return
    var value by remember { mutableStateOf(s.tagName) }
    var enabled by remember { mutableStateOf(s.thoughtTag != null) }
    val name = thoughtName(value)
    AlertDialog(onDismissRequest={ editing=false },title={ Text("手写思考") },text={
        Column(Modifier.verticalScroll(rememberScrollState())) {
            Toggle("折叠回复中的标签内容",enabled) { enabled=it }
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(value,{ value=it },Modifier.fillMaxWidth(),singleLine=true,enabled=enabled,
                label={ Text("标签名") },placeholder={ Text("heart") },isError=enabled && name==null)
            if (enabled && name == null) {
                Txt("请用字母、汉字或下划线开头，最多 32 个字符。还可使用数字、点和短横线。",13,Muted)
            } else if (enabled) {
                Txt("<$name>写在这里的心声</$name>",14,Accent,Modifier.padding(vertical=10.dp))
                Txt("请让模型在回复中使用这对标签。点爱心展开，星标仍显示原有摘要。",14,Muted)
            }
            Txt("仅影响这台手机的显示。更换或关闭标签后，旧标签及内容会以原文显示。",13,Muted,Modifier.padding(top=9.dp))
            TextButton(onClick={value="heart"; enabled=true}) { Text("恢复默认标签") }
        }
    },confirmButton={
        TextButton(enabled=!enabled || name!=null,onClick={
            s.configureTag(enabled,name ?: s.tagName)
            editing=false
        }) { Text("保存") }
    },dismissButton={ TextButton(onClick={ editing=false }) { Text("取消") } })
}

@Composable fun Connection(s: CompanionState) {
    var address by remember { mutableStateOf(s.api?.address ?: "") }
    var token by remember { mutableStateOf("") }
    var result by remember { mutableStateOf("") }
    var remove by remember { mutableStateOf(false) }
    Art(2,Modifier.size(108.dp))
    Txt("连接 Cynthia",23,strong=true)
    Txt("请输入网关的设备接口根地址，内嵌模式需包含 /api/companion。",14,Muted,Modifier.padding(vertical=10.dp))
    OutlinedTextField(address,{address=it;result=""},Modifier.fillMaxWidth(),label={Text("网关地址")},
        placeholder={Text("https://example.com/api/companion")},singleLine=true,
        keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Uri),enabled=!s.connecting)
    Spacer(Modifier.height(12.dp))
    OutlinedTextField(token,{token=it;result=""},Modifier.fillMaxWidth(),label={Text("设备凭证")},
        singleLine=true,visualTransformation=PasswordVisualTransformation(),
        keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Password),enabled=!s.connecting)
    Txt("请使用专为 Lune 签发的设备凭证。凭证在本机加密保存，聊天记录不写入本机数据库。",14,Muted,
        Modifier.padding(vertical=14.dp))
    val ok = address.isNotBlank() && token.isNotBlank() && !s.connecting && !s.sending
    OutlinedButton(onClick={s.connect(address,token,false) {result=it}},Modifier.fillMaxWidth(),enabled=ok) {Text("测试连接")}
    if (s.connecting || result.isNotEmpty()) Txt(if(s.connecting)"正在验证…" else result,15,Accent)
    Button(onClick={s.connect(address,token,true) {result=it}},Modifier.fillMaxWidth(),enabled=ok) {Text("保存并进入聊天")}
    if (!s.demo) {
        TextButton(onClick={remove=true}) {Text("清除本机凭证，回到演示")}
        if (remove) AlertDialog(onDismissRequest={remove=false},title={Text("清除本机凭证？")},
            text={Text("网关上的对话和记忆不会删除。")},
            confirmButton={TextButton(onClick={remove=false;s.disconnect()}){Text("确认")}},
            dismissButton={TextButton(onClick={remove=false}){Text("返回")}})
    }
}
