package app.ccr.mobile

import androidx.compose.animation.*
import androidx.compose.animation.core.*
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
import androidx.compose.foundation.gestures.scrollBy
import kotlinx.coroutines.Job
import kotlin.coroutines.coroutineContext
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import kotlinx.coroutines.launch
import java.time.*
import java.time.format.DateTimeFormatter
import java.util.Locale

@Composable fun Chat(s: CompanionState, keyboard: Boolean, state: LazyListState,
                     expanded: MutableMap<String,Boolean>) {
    val chrome = LocalChrome.current
    val last = s.latest
    val notes = s.data("life/mood").rows("notes").associate { it.str("message_id") to it.str("label") }
    val history = s.lines.asReversed()
    val zone = ZoneId.systemDefault()
    val nearBottom by remember { derivedStateOf { state.firstVisibleItemIndex <= 1 } }
    val draft = s.partial?.text
    val scope = rememberCoroutineScope()
    // One inline toolbar for the whole conversation, independent of the two note states.
    var actionKey by remember(s.session, s.lines.lastOrNull()?.id) { mutableStateOf<String?>(null) }
    var reveal by remember { mutableStateOf<Job?>(null) }
    fun flip(id: String, key: String) {
        actionKey = null
        reveal?.cancel()
        val opening = expanded[key] != true
        if (opening) expanded[key] = true else expanded.remove(key)
        reveal = scope.launch { state.keepNoteVisible("msg-" + id, opening) }
    }
    LaunchedEffect(s.lines.lastOrNull()?.id, keyboard, draft, s.plus, chrome.bottom) {
        if (nearBottom || s.lines.lastOrNull()?.mine == true) state.scrollToItem(0)
    }
    // The list fills the screen; the header and the input dock float over it.
    Box(Modifier.fillMaxSize().glassSource()) {
        if (s.painting) androidx.compose.foundation.Image(
            androidx.compose.ui.res.painterResource(R.drawable.lune_painting), null,
            Modifier.fillMaxSize(), contentScale=androidx.compose.ui.layout.ContentScale.Crop, alpha=.4f)
        LazyColumn(Modifier.fillMaxSize().padding(horizontal=12.dp), state, reverseLayout=true,
            verticalArrangement = Arrangement.spacedBy(if (s.compact) 8.dp else 15.dp, Alignment.Top),
            contentPadding = PaddingValues(top = chrome.top + 8.dp, bottom = chrome.bottom + 8.dp)) {
            if (!draft.isNullOrEmpty() || s.workingTurn.isNotEmpty() || s.sending) {
                item(key="typing") {
                    Row(verticalAlignment = if (s.liveTools.isEmpty()) Alignment.CenterVertically else Alignment.Top) {
                        Art(0, Modifier.size(s.avatars.dp))
                        val visible = remember(draft,s.thoughtTag) { draft.orEmpty().livePreview(s.thoughtTag) }
                        Column(Modifier.padding(horizontal=12.dp).chip(s.painting)) {
                            LiveTools(s.liveTools)
                            if (s.liveTools.isEmpty() || !draft.isNullOrBlank()) {
                                SelectionContainer { Txt(visible, s.size, Muted) }
                            }
                        }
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
                            DateDivider(day.format(dayLabel), Modifier.padding(bottom = 9.dp), s.painting)
                        }
                    }
                    if (line.proactive) Txt("主动来信  ·  " + channel(line.source.substringAfter(':')),12,Accent,
                        Modifier.padding(start=(s.avatars+10).dp,top=5.dp,bottom=3.dp).chip(s.painting))
                    if (!line.mine && line.tools.isNotEmpty()) key(key) {
                        val toolKey = "$key/tools"
                        ToolHistory(s,line,expanded[toolKey] == true,{ flip(line.id,toolKey) }) {
                            reveal?.cancel()
                            reveal = scope.launch { state.keepNoteVisible("msg-" + line.id, true) }
                        }
                    }
                    val heartKey = "$key/heart"
                    Bubble(s, line, expanded[key] == true, expanded[heartKey] == true,
                        flipHeart = { flip(line.id,heartKey) },
                        actionsOpen = actionKey == key,
                        onActions = { show -> actionKey = if (show) key else null },
                        toggle = { flip(line.id,key) })
                    notes[line.id]?.takeIf { s.settings.yes("show_notes") || !s.demo }?.let { note ->
                        Row(Modifier.padding(start=(s.avatars+10).dp).chip(s.painting)
                            .clickable(onClickLabel="此刻的心情") { s.sheet = Sheet.MOOD }
                            .padding(vertical=3.dp),
                            verticalAlignment=Alignment.CenterVertically) {
                            Icon(Lucide.Activity, null, Modifier.size(14.dp), tint=Accent)
                            Spacer(Modifier.width(5.dp))
                            Txt(note,13,Accent)
                        }
                    }
                    if (s.displayUsage && last != null && last.str("message_id") == line.id) {
                        val alert = when {
                            last.long("input") > s.high -> "  · 偏高"
                            last.long("input") < s.low -> "  · 偏低"
                            else -> ""
                        }
                        Txt("↑ ${last.count("input")}    ↓ ${last.count("output")}    命中 ${last.pct("cache_ratio")}$alert  ›",
                            13, if (alert.isBlank()) Muted else MaterialTheme.colorScheme.error,
                            Modifier.padding(start=(s.avatars + 7).dp).chip(s.painting).clickable { s.sheet = Sheet.USAGE }
                                .padding(vertical=5.dp))
                    }
                }
            }
            if (s.more) item { TextButton(onClick = s::older) { Text(if (s.loadingOlder) "读取中…" else "更早的消息") } }
            if (s.demo) item {
                DateDivider("June 14, Sunday", Modifier, s.painting)
            }
        }
        if (!nearBottom) {
            Surface(Modifier.align(Alignment.BottomCenter).padding(bottom = chrome.bottom + 6.dp), shape=CircleShape,
                color=Card, border=BorderStroke(1.dp, Rule)) {
                Glyph(Lucide.ArrowDown, "回到最新") { scope.launch { state.animateScrollToItem(0) } }
            }
        }
    }
}

// The one place that says the app is offline or out of sync. Tapping it
// opens the gateway connection or retries.
@Composable fun SyncNotice(s: CompanionState) {
    val text = when {
        s.sync.isNotBlank() -> s.sync + " · 点此重连"
        s.demo -> "离线演示"
        else -> return
    }
    Box(Modifier.fillMaxWidth(), Alignment.Center) {
        Txt(text, 13, Accent, Modifier.background(Card, CircleShape).border(1.dp, Rule, CircleShape)
            .clickable(onClickLabel = if (s.sync.isNotBlank()) "重连" else "连接网关") {
                if (s.sync.isNotBlank()) s.reconnect++ else s.go(Screen.CONNECT)
            }.heightIn(min=32.dp).padding(horizontal=12.dp, vertical=5.dp))
    }
}

@Composable fun ChatDock(s: CompanionState, keyboard: Boolean) {
    val pick = rememberPicker(s)
    Column(Modifier.fillMaxWidth()) {
        DraftExtras(s)
        Composer(s, keyboard)
        AnimatedVisibility(s.plus,
            enter=expandVertically(tween(240),expandFrom=Alignment.Top)+fadeIn(tween(160)),
            exit=shrinkVertically(tween(180),shrinkTowards=Alignment.Top)+fadeOut(tween(120))) {
            // The menu floats over messages, so it needs its own opaque card.
            Box(Modifier.padding(horizontal=12.dp).background(Card, RoundedCornerShape(8.dp))
                .border(1.dp, Rule, RoundedCornerShape(8.dp))) {
                QuickActions(s,pick)
            }
        }
    }
}

@Composable private fun QuickActions(s: CompanionState, pick: (String) -> Unit) {
    val focus = LocalFocusManager.current
    Column {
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
                        Box(Modifier.size(48.dp).background(Blush, RoundedCornerShape(8.dp)), Alignment.Center) {
                            Icon(icon, label, Modifier.size(21.dp))
                        }
                        Txt(label, 14, modifier=Modifier.padding(top=4.dp))
                    }
                }
            }
        }
    }
}

// In a reversed list the bottom edge stays anchored. Once the expanded note
// reaches the top, reveal its beginning instead of scrolling past the original line.
private suspend fun LazyListState.keepNoteVisible(key: String, opening: Boolean) {
    val durationScale = coroutineContext[MotionDurationScale]?.scaleFactor ?: 1f
    // Use the same frame clock as AnimatedVisibility. A slow measure of a long
    // note can exhaust a wall-clock timeout before the final layout is visible.
    val start = withFrameMillis { it }
    var elapsed = 0L
    do {
        if (isScrollInProgress) return
        val layout = layoutInfo
        val item = layout.visibleItemsInfo.find { it.key == key } ?: return
        val limit = layout.viewportEndOffset - layout.afterContentPadding
        val shift = if (opening) (item.offset + item.size - limit).coerceAtLeast(0)
            else (item.offset - minOf(0, limit-item.size)).coerceAtMost(0)
        if (shift != 0) scrollBy(shift.toFloat())
        if (elapsed >= NOTE_ENTER_MS * durationScale + 80) break
        elapsed = withFrameMillis { it } - start
    } while (true)
}

private val dayLabel = DateTimeFormatter.ofPattern("yyyy 年 M 月 d 日  EEEE", Locale.CHINA)

// Small text that sits straight on the painting gets a solid chip to keep 4.5:1 contrast.
@Composable fun Modifier.chip(on: Boolean): Modifier =
    if (on) background(Paper, RoundedCornerShape(8.dp)).padding(horizontal=6.dp) else this

@Composable private fun DateDivider(text: String, modifier: Modifier, painting: Boolean) {
    Row(modifier.fillMaxWidth().padding(horizontal=14.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) { DividerLine() }
        Txt(text, 13, Accent, Modifier.padding(horizontal=14.dp).chip(painting), italic=true)
        Box(Modifier.weight(1f)) { DividerLine() }
    }
}

@Composable fun Bubble(s: CompanionState, line: Line, open: Boolean,
                       heartOpen: Boolean = false, flipHeart: () -> Unit = {},
                       actionsOpen: Boolean = false, onActions: ((Boolean) -> Unit)? = null,
                       toggle: () -> Unit) {
    val mine = line.mine
    val text = remember(line, s.thoughtTag) { line.present(s.thoughtTag) }
    val hasHeart = text.notes.isNotEmpty()
    val hasSummary = line.summary.isNotBlank()
    val marked = hasHeart || hasSummary
    val radius = s.radius.dp
    val shape = RoundedCornerShape(radius, if (marked) minOf(radius, 4.dp) else radius, radius, radius)
    val surface = if (mine) Blush else Card
    val topGap = if (marked) 4.dp else 0.dp
    Row(Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start) {
        if (!mine) {
            Box(Modifier.padding(top=topGap)) {
                Art(0, Modifier.size(s.avatars.dp).clickable(onClickLabel="此刻的心情") {
                    s.load("life/mood")
                    s.sheet = Sheet.MOOD
                })
            }
            Spacer(Modifier.width(8.dp))
        }
        Column(Modifier.weight(1f, fill=false).padding(start=if (mine) 30.dp else 0.dp,
            end=if (mine || marked) 0.dp else 30.dp),
            horizontalAlignment=if (mine) Alignment.End else Alignment.Start) {
            val decorated = Modifier.padding(top=topGap, end=if (marked) NoteTarget / 2 else 0.dp)
                .widthIn(min=if (hasHeart && hasSummary) NoteTarget * 1.5f else 0.dp)
                .clip(shape).background(bubbleFill(surface))
                .then(if (!mine) Modifier.border(1.dp, Rule, shape) else Modifier)
            val tap = if (onActions == null) Modifier else Modifier.clickable(
                onClickLabel=if (actionsOpen) "收起消息操作" else "展开消息操作"
            ) { onActions(!actionsOpen) }
            Box {
                // Keep the selection container in place as the toolbar opens and closes.
                Column(decorated.then(tap).padding(horizontal=11.dp,vertical=5.dp)) {
                    if (line.quote.isNotEmpty()) {
                        val deleted = if (line.quote.yes("source_deleted")) "原消息已删除 · " else ""
                        Txt("↳  " + deleted + line.quote.str("text"),13,Muted,lines=3)
                    } else if (mine && line.replyTo.isNotEmpty()) {
                        val ref = s.lines.find { it.id == line.replyTo }
                        Txt("↳  " + (ref?.present(s.thoughtTag)?.preview ?: "引用的消息未载入或已删除"),13,Muted,lines=2)
                    }
                    if (line.attachment.str("mime") == "image/jpeg") {
                        PhotoThumbnail(s,line)
                        Spacer(Modifier.height(4.dp))
                    } else if (line.attachment.isNotEmpty()) Txt("▧  " + line.attachment.str("name"),14,Accent,lines=1)
                    QuotableText({ picked -> line.quoteRef(s.thoughtTag, picked)?.let { s.quoteSelection(line, it) } }) {
                        Txt(text.preview, s.size)
                    }
                }
                if (marked) {
                    // Center the last mark on the corner, independent of text wrapping.
                    Row(Modifier.align(Alignment.TopEnd).offset(y=topGap - NoteTarget / 2)) {
                        if (hasHeart) NoteMark(NoteKind.Heart,heartOpen,surface,flipHeart)
                        if (hasSummary) NoteMark(NoteKind.Summary,open,surface,toggle)
                    }
                }
            }
            if (onActions != null) key(line.version) {
                AnimatedVisibility(actionsOpen,
                    enter=expandVertically(tween(190),expandFrom=Alignment.Top) + fadeIn(tween(145)),
                    exit=shrinkVertically(tween(150),shrinkTowards=Alignment.Top) + fadeOut(tween(100))) {
                    BubbleActions(s,line,text.preview) { onActions(false) }
                }
            }
            key(line.version, s.thoughtTag) {
                if (hasSummary) InlineNote(NoteKind.Summary,open,listOf(line.summary),solid=s.painting,toggle=toggle)
                if (hasHeart) InlineNote(NoteKind.Heart,heartOpen,text.notes,text.unfinished,s.painting,flipHeart)
            }
            if (!mine) Question(s,line.ask)
        }
        if (mine) {
            Spacer(Modifier.width(8.dp))
            Art(1, Modifier.size(s.avatars.dp))
        }
    }
}

@Composable fun Composer(s: CompanionState, keyboard: Boolean) {
    val focus = LocalFocusManager.current
    val controller = LocalSoftwareKeyboardController.current
    val dictate = rememberDictation(s)
    val gate = s.api
    val cloud = s.features.yes("transcribe") && "audio/wav" in s.data("bootstrap").obj("transcribe").strings("formats")
    var recording by remember(gate) { mutableStateOf(false) }
    if (recording && gate != null) DictationDialog(s,gate,{ recording=false },dictate)
    var active by remember { mutableStateOf(false) }
    // Collapse to the pill once a message is on its way, and whenever the
    // keyboard closes on an empty field. The + menu keeps it collapsed.
    val expanded = !s.plus && (active || (s.composing.isNotEmpty() && !s.sending))
    LaunchedEffect(keyboard) { if (!keyboard && s.composing.isEmpty()) focus.clearFocus() }
    // 28dp is a full pill at the collapsed height and stays soft when expanded.
    val shape = RoundedCornerShape(28.dp)
    val addAngle by animateFloatAsState(if (s.plus) 45f else 0f, tween(210))
    fun clear() { focus.clearFocus(); controller?.hide() }
    val add: @Composable () -> Unit = {
        Box(Modifier.rotate(addAngle)) {
            Glyph(Lucide.Plus, if (s.plus) "关闭菜单" else "添加") {
                clear()
                s.plus = !s.plus
            }
        }
    }
    val buttons: @Composable () -> Unit = {
        Glyph(Lucide.Mic, "语音输入") { clear(); if (cloud) recording=true else dictate() }
        val hasText = s.composing.isNotBlank() || s.upload != null
        val busy = s.busy
        Box(Modifier.padding(end=5.dp).size(37.dp).clip(CircleShape).background(Accent)
            .clickable {
                if (busy) s.stopReply()
                else if (hasText) { s.plus = false; s.send(); clear() }
                else { clear(); s.sheet=Sheet.VOICE }
            }, Alignment.Center) {
            Icon(if (busy) Lucide.Square else if (hasText) Lucide.ArrowUp else Lucide.AudioLines,
                if (busy) "停止回复" else if (hasText) "发送" else "语音",
                Modifier.size(20.dp), tint=MaterialTheme.colorScheme.onPrimary)
        }
    }
    Surface(Modifier.padding(horizontal=12.dp, vertical=6.dp).fillMaxWidth().glassFill(shape), shape=shape,
        color=Color.Transparent, border=BorderStroke(1.dp, Rule)) {
        Column(Modifier.animateContentSize(tween(220, easing=FastOutSlowInEasing)).padding(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (!expanded) add()
                BasicTextField(s.composing, { s.composing = it }, Modifier.weight(1f)
                    .onFocusChanged { active = it.isFocused; if (active) s.plus = false }
                    .padding(horizontal=if (expanded) 13.dp else 4.dp, vertical=9.dp),
                    maxLines=if (expanded) 6 else 1, cursorBrush=SolidColor(Accent),
                    textStyle=LocalTextStyle.current.copy(fontSize=s.size.sp, lineHeight=(s.size * 1.45f).sp),
                    decorationBox={ field ->
                        Box {
                            if (s.composing.isEmpty()) Txt(if (s.openAsk.isNotEmpty() && s.replacement == null) "也可以直接回答…" else "写点什么…", s.size, Muted, lines=1)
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

private val clockLabel = DateTimeFormatter.ofPattern("HH:mm", Locale.CHINA)

@Composable private fun MiniAction(icon: ImageVector, name: String, enabled: Boolean = true, click: () -> Unit) {
    Box(Modifier.size(38.dp,34.dp).clip(CircleShape).clickable(enabled=enabled, onClickLabel=name, role=androidx.compose.ui.semantics.Role.Button, onClick=click),
        Alignment.Center) {
        Icon(icon, name, Modifier.size(16.dp), tint=if (enabled) Muted else Muted.copy(alpha=.4f))
    }
}

@Composable private fun BubbleActions(s: CompanionState, line: Line, text: String, close: () -> Unit) {
    val clipboard = androidx.compose.ui.platform.LocalClipboard.current
    val scope = rememberCoroutineScope()
    var confirm by remember { mutableStateOf("") }
    val zone = ZoneId.systemDefault()
    val clock = remember(line.time) {
        runCatching { Instant.parse(line.time).atZone(zone).format(clockLabel) }.getOrNull()
    }
    Row(Modifier.then(if (s.painting) Modifier.background(Paper, CircleShape) else Modifier),
        verticalAlignment=Alignment.CenterVertically) {
        if (clock != null) Txt(clock, 12, Muted, Modifier.padding(start=10.dp, end=4.dp))
        MiniAction(Lucide.Copy, "复制") {
            scope.launch {
                clipboard.setClipEntry(androidx.compose.ui.platform.ClipEntry(android.content.ClipData.newPlainText("Lune", text)))
                s.tell("已复制")
                close()
            }
        }
        if (!line.mine && line == s.lines.lastOrNull() && !line.proactive) MiniAction(Lucide.RotateCcw, "重新生成", s.canAct) { confirm = "regenerate" }
        MiniAction(Lucide.Trash2, "删除整轮对话", s.canAct) { confirm = "delete" }
        MiniAction(Lucide.Ellipsis, "更多消息操作") { close(); s.actions(line) }
    }
    if (confirm.isNotEmpty()) {
        val regenerate = confirm == "regenerate"
        AlertDialog(onDismissRequest={ confirm="" },
            title={ Text(if (regenerate) "重新生成回复？" else "删除整轮对话") },
            text={ Text(when {
                regenerate && s.demo -> "仅修改本次演示。"
                regenerate -> "这会重新调用网关模型，可能产生费用。原回复保留在版本列表中。"
                else -> "这会从共享对话删除这一轮问答、附件和所有回复版本，已执行的工具和已投递的记忆不会撤回。"
            }) },
            confirmButton={ TextButton(onClick={
                confirm=""
                close()
                if (regenerate) s.regenerate(line) else s.remove(line)
            }) { Text(if (regenerate) "确认" else "确认删除") } },
            dismissButton={ TextButton(onClick={ confirm="" }) { Text("取消") } })
    }
}
