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

import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import kotlinx.coroutines.launch
import java.time.*
import java.time.format.DateTimeFormatter
import java.util.Locale

@Composable fun ColumnScope.Chat(s: CompanionState, keyboard: Boolean) {
    val state = rememberLazyListState()
    val pick = rememberPicker(s)
    val last = s.latest
    val notes = s.data("life/mood").rows("notes").associate { it.str("message_id") to it.str("label") }
    val history = s.lines.asReversed()
    val zone = ZoneId.systemDefault()
    val focus = LocalFocusManager.current
    val nearBottom by remember { derivedStateOf { state.firstVisibleItemIndex <= 1 } }
    val expanded = remember(s.thoughtTag) { mutableStateMapOf<String, Boolean>() }
    val draft = s.partial?.text
    LaunchedEffect(s.lines.lastOrNull()?.id, keyboard, draft, s.plus) {
        if (nearBottom || s.lines.lastOrNull()?.mine == true) state.scrollToItem(0)
    }
    if (s.sync.isNotBlank()) {
        Txt(s.sync + " · 点此重连", 13, Accent, Modifier.align(Alignment.CenterHorizontally)
            .clickable { s.reconnect++ }.padding(6.dp))
    }
    Box(Modifier.fillMaxWidth().weight(1f)) {
        LazyColumn(Modifier.fillMaxSize().padding(horizontal=12.dp), state, reverseLayout=true,
            verticalArrangement = Arrangement.spacedBy(if (s.compact) 9.dp else 15.dp, Alignment.Top),
            contentPadding = PaddingValues(vertical = 12.dp)) {
            if (!draft.isNullOrEmpty() || s.workingTurn.isNotEmpty() || s.sending) {
                item(key="typing") {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Art(0, Modifier.size(s.avatars.dp))
                        val visible = remember(draft,s.thoughtTag) { draft.orEmpty().livePreview(s.thoughtTag) }
                        SelectionContainer { Txt(visible, s.size, Muted, Modifier.padding(horizontal=12.dp)) }
                    }
                }
            }
            itemsIndexed(history, key = { _, line -> "msg-" + line.id }) { index, line ->
                val key = line.id + "/" + line.version
                Column {
                    if (!s.demo) {
                        val previous = history.getOrNull(index + 1)
                        val day = remember(line.time, zone) { line.day(zone) }
                        val earlier = remember(previous?.time, zone) { previous?.day(zone) }
                        if (day != null && day != earlier) {
                            DateDivider(day.format(dayLabel), Modifier.padding(bottom = 9.dp))
                        }
                    }
                    if (line.proactive) Txt("主动来信  ·  " + channel(line.source.substringAfter(':')),12,Accent,
                        Modifier.padding(start=(s.avatars+10).dp,top=5.dp,bottom=3.dp))
                    val heartKey = "$key/heart"
                    Bubble(s, line, expanded[key] == true, expanded[heartKey] == true,
                        { expanded[heartKey] = expanded[heartKey] != true }) {
                        expanded[key] = expanded[key] != true
                    }
                    notes[line.id]?.takeIf { s.settings.yes("show_notes") || !s.demo }?.let { note ->
                        Txt("♡  $note", 13, Accent, Modifier.padding(start = (s.avatars + 10).dp)
                            .clickable { s.sheet = Sheet.MOOD }.padding(vertical=3.dp))
                    }
                    if (s.displayUsage && last != null && last.str("message_id") == line.id) {
                        val alert = when {
                            last.long("input") > s.high -> "  · 偏高"
                            last.long("input") < s.low -> "  · 偏低"
                            else -> ""
                        }
                        Txt("↑ ${last.count("input")}    ↓ ${last.count("output")}    命中 ${last.pct("cache_ratio")}$alert  ›",
                            13, if (alert.isBlank()) Muted else Color(0xffa04a4e),
                            Modifier.padding(start=(s.avatars + 7).dp).clickable { s.sheet = Sheet.USAGE }
                                .padding(vertical=5.dp))
                    }
                }
            }
            if (s.more) item { TextButton(onClick = s::older) { Text(if (s.loadingOlder) "读取中…" else "更早的消息") } }
            if (s.demo) item {
                DateDivider("离线演示  ·  June 14, Sunday", Modifier.clickable { s.go(Screen.CONNECT) })
            }
        }
        if (!nearBottom) {
            val scope = rememberCoroutineScope()
            Surface(Modifier.align(Alignment.BottomCenter).padding(6.dp), shape=CircleShape,
                color=Color.White, shadowElevation=4.dp) {
                Glyph(Lucide.ArrowDown, "回到最新") { scope.launch { state.animateScrollToItem(0) } }
            }
        }
    }
    DraftExtras(s)
    Composer(s, keyboard)
    if (s.plus) {
        val actions = listOf(
            Triple(Lucide.Camera, "拍照", null), Triple(Lucide.Images, "相册", null),
            Triple(Lucide.Paperclip, "文件", null), Triple(Lucide.Calendar, "计划", Screen.PLANS),
            Triple(Lucide.Box, "工具", Screen.TOOLS), Triple(Lucide.Layers, "模型", Screen.MODELS))
        actions.chunked(3).forEach { group ->
            Row(Modifier.fillMaxWidth().padding(vertical=7.dp)) {
                group.forEach { (icon, label, route) ->
                    Column(Modifier.weight(1f).clickable {
                        focus.clearFocus()
                        if (route != null) s.go(route) else { s.plus=false; pick(label) }
                    }, horizontalAlignment = Alignment.CenterHorizontally) {
                        Box(Modifier.size(48.dp).background(Blush, RoundedCornerShape(15.dp)), Alignment.Center) {
                            Icon(icon, label, Modifier.size(21.dp))
                        }
                        Txt(label, 14, modifier=Modifier.padding(top=4.dp))
                    }
                }
            }
        }
    }
}

private val dayLabel = DateTimeFormatter.ofPattern("yyyy 年 M 月 d 日  EEEE", Locale.CHINA)

@Composable private fun DateDivider(text: String, modifier: Modifier) {
    Row(modifier.fillMaxWidth().padding(horizontal=14.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) { DividerLine() }
        Txt(text, 13, Accent, Modifier.padding(horizontal=14.dp), italic=true)
        Box(Modifier.weight(1f)) { DividerLine() }
    }
}

@Composable fun Bubble(s: CompanionState, line: Line, open: Boolean,
                       heartOpen: Boolean = false, flipHeart: () -> Unit = {}, toggle: () -> Unit) {
    val mine = line.mine
    val text = remember(line, s.thoughtTag) { line.present(s.thoughtTag) }
    val hasHeart = text.notes.isNotEmpty()
    val hasSummary = line.summary.isNotBlank()
    val shape = RoundedCornerShape(s.radius.dp)
    Row(Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start) {
        if (!mine) {
            Art(0, Modifier.size(s.avatars.dp).clickable(onClickLabel="此刻的心情") {
                s.load("life/mood")
                s.sheet = Sheet.MOOD
            })
            Spacer(Modifier.width(8.dp))
        }
        Column(Modifier.weight(1f, fill=false).padding(start=if (mine) 30.dp else 0.dp,
            end=if (mine) 0.dp else 30.dp)) {
            Box {
                val decorated = Modifier.clip(shape).background(if (mine) Blush else Color.White.copy(alpha=.72f))
                    .then(if (!mine) Modifier.border(.75.dp, Accent.copy(alpha=.35f), shape) else Modifier)
                Box(decorated.widthIn(min=if (hasHeart && hasSummary) 54.dp else 0.dp)
                    .padding(horizontal=11.dp, vertical=5.dp)) {
                    Column(Modifier.combinedClickable(
                        onClickLabel=when {
                            hasSummary -> "切换摘要"
                            hasHeart -> "切换手写思考"
                            else -> "消息操作"
                        },
                        onClick={
                            when {
                                hasSummary -> toggle()
                                hasHeart -> flipHeart()
                                else -> s.actions(line)
                            }
                        },
                        onLongClickLabel="消息操作", onLongClick={ s.actions(line) }
                    )) {
                        if (mine && line.replyTo.isNotEmpty()) {
                            val ref = s.lines.find { it.id == line.replyTo }
                            Txt("↳  " + (ref?.present(s.thoughtTag)?.preview ?: "引用的消息未载入或已删除"),13,Muted,lines=2)
                        }
                        if (line.attachment.isNotEmpty()) Txt("▧  " + line.attachment.str("name"),14,Accent,lines=1)
                        Txt(text.preview, s.size)
                    }
                }
                if (hasSummary || hasHeart) {
                    Row(Modifier.align(Alignment.TopEnd).offset(16.dp, (-15).dp)) {
                        if (hasSummary) NoteBadge(Lucide.Sparkle,"思考摘要",open,toggle)
                        if (hasHeart) NoteBadge(Lucide.Heart,"手写思考",heartOpen,flipHeart)
                    }
                }
            }
            if (open && hasSummary) NoteDetails("✧  思考摘要",listOf(line.summary),toggle)
            if (heartOpen && hasHeart) {
                val title = if (text.unfinished) "♡  手写思考 · 标签未闭合" else "♡  手写思考"
                NoteDetails(title,text.notes,flipHeart)
            }
        }
        if (mine) {
            Spacer(Modifier.width(8.dp))
            Art(1, Modifier.size(s.avatars.dp))
        }
    }
}

@Composable private fun NoteBadge(icon: ImageVector, label: String, open: Boolean, toggle: () -> Unit) {
    Icon(icon, (if (open) "收起" else "展开") + label,
        Modifier.size(32.dp).clickable(onClick=toggle).padding(8.dp)
            .background(if (open) Blush else Paper, CircleShape), tint=Accent)
}

@Composable private fun NoteDetails(title: String, notes: List<String>, toggle: () -> Unit) {
    Row(Modifier.padding(start=6.dp, top=8.dp).height(IntrinsicSize.Min).clickable(onClick=toggle)) {
        Spacer(Modifier.width(2.dp).fillMaxHeight().background(Accent.copy(alpha=.45f)))
        Column(Modifier.padding(start=10.dp)) {
            Txt("$title  ⌃",14,Accent)
            Txt(notes.joinToString("\n\n"),14,Muted)
        }
    }
}

@Composable fun Composer(s: CompanionState, keyboard: Boolean) {
    val focus = LocalFocusManager.current
    val controller = LocalSoftwareKeyboardController.current
    val dictate = rememberDictation(s)
    var active by remember { mutableStateOf(false) }
    val expanded = !s.plus && (active || keyboard || s.composing.isNotEmpty())
    val shape = RoundedCornerShape(if (expanded) 25.dp else 32.dp)
    fun clear() { focus.clearFocus(); controller?.hide() }
    val add: @Composable () -> Unit = {
        Glyph(if (s.plus) Lucide.X else Lucide.Plus, if (s.plus) "关闭菜单" else "添加") {
            clear()
            s.plus = !s.plus
        }
    }
    val buttons: @Composable () -> Unit = {
        Glyph(Lucide.Mic, "语音输入") { clear(); dictate() }
        val hasText = s.composing.isNotBlank() || s.upload != null
        val busy = s.busy
        Box(Modifier.padding(end=5.dp).size(37.dp).clip(CircleShape).background(Accent)
            .clickable {
                if (busy) s.stopReply()
                else if (hasText) { s.plus = false; s.send() }
                else { clear(); s.sheet=Sheet.VOICE }
            }, Alignment.Center) {
            Icon(if (busy) Lucide.Square else if (hasText) Lucide.ArrowUp else Lucide.AudioLines,
                if (busy) "停止回复" else if (hasText) "发送" else "语音",
                Modifier.size(20.dp), tint=Color.White)
        }
    }
    Surface(Modifier.padding(horizontal=12.dp, vertical=6.dp).fillMaxWidth(), shape=shape,
        shadowElevation=6.dp, color=Color.White, border=BorderStroke(.7.dp, Rule)) {
        Column(Modifier.padding(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (!expanded) add()
                BasicTextField(s.composing, { s.composing = it }, Modifier.weight(1f)
                    .onFocusChanged { active = it.isFocused; if (active) s.plus = false }
                    .padding(horizontal=if (expanded) 13.dp else 4.dp, vertical=9.dp),
                    maxLines=if (expanded) 6 else 1, cursorBrush=SolidColor(Accent),
                    textStyle=LocalTextStyle.current.copy(fontSize=s.size.sp, lineHeight=(s.size * 1.45f).sp),
                    decorationBox={ field ->
                        Box {
                            if (s.composing.isEmpty()) Txt(if (s.demo) "离线演示…" else "写点什么…", s.size, Muted, lines=1)
                            field()
                        }
                    })
                if (!expanded) buttons()
            }
            if (expanded) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    add()
                    Glyph(Lucide.Box, "网关工具") { clear(); s.go(Screen.TOOLS) }
                    Spacer(Modifier.weight(1f))
                    Txt("主模型 ﹀", 14, modifier=Modifier.clickable { clear(); s.go(Screen.MODELS) }.padding(9.dp))
                    buttons()
                }
            }
        }
    }
}
