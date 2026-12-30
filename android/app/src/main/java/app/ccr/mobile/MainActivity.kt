@file:OptIn(ExperimentalMaterial3Api::class)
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

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.SystemBarStyle
import androidx.activity.viewModels
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.res.imageResource
import androidx.compose.ui.platform.LocalFocusManager
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.flow.collectLatest

class MainActivity : ComponentActivity() {
    val state: CompanionState by viewModels()
    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        if (intent.action == Alerts.OPEN) state.go(Screen.CHAT)
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val bars = SystemBarStyle.light(android.graphics.Color.TRANSPARENT, android.graphics.Color.BLACK)
        enableEdgeToEdge(statusBarStyle = bars, navigationBarStyle = bars)
        setContent { Cynthia(state) }
    }
}

val Ink = Color(0xff292329)
val Muted = Color(0xff756674)
val Paper = Color(0xfffbf8fb)
val Rule = Color(0xffe7dfe6)
val palette = listOf(0xffab767a, 0xff936985, 0xff85739c, 0xff6c8372, 0xff987859, 0xff677795).map { Color(it) }
val face = FontFamily(Font(R.font.ccr_serif))
val Accent: Color @Composable get() = MaterialTheme.colorScheme.primary
val Blush: Color @Composable get() = MaterialTheme.colorScheme.secondaryContainer
val LocalArt = staticCompositionLocalOf<ImageBitmap> { error("No art") }

@Composable fun Art(index: Int, modifier: Modifier) {
    val image = LocalArt.current
    val pos = when (index) {
        0 -> IntOffset(83, 61)
        1 -> IntOffset(672, 61)
        2 -> IntOffset(0, 627)
        else -> IntOffset(627, 627)
    }
    val side = if (index < 2) 490 else 627
    Canvas(if (index < 2) modifier.clip(CircleShape) else modifier) {
        drawImage(image, srcOffset = pos, srcSize = IntSize(side, side),
            dstSize = IntSize(size.width.toInt(), size.height.toInt()))
    }
}

@Composable fun Txt(text: String, sp: Int = 16, color: Color = Ink,
                    modifier: Modifier = Modifier, strong: Boolean = false,
                    lines: Int = Int.MAX_VALUE, italic: Boolean = false) {
    Text(text, modifier, color, fontSize = sp.sp, fontStyle = if (italic) FontStyle.Italic else FontStyle.Normal,
        fontWeight = if (strong) FontWeight.SemiBold else FontWeight.Normal,
        lineHeight = (sp * 1.47f).sp, maxLines = lines, overflow = TextOverflow.Ellipsis)
}
@Composable fun Glyph(icon: ImageVector, name: String, dp: Int = 21, color: Color = Ink, click: () -> Unit) {
    Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = name, onClick = click), Alignment.Center) {
        Icon(icon, name, Modifier.size(dp.dp), tint = color)
    }
}
@Composable fun Pill(click: (() -> Unit)? = null, body: @Composable RowScope.() -> Unit) {
    Row(Modifier.shadow(7.dp, CircleShape, spotColor = Accent.copy(alpha=.42f), ambientColor = Accent.copy(alpha=.24f))
        .background(Color.White.copy(alpha=.93f), CircleShape).clip(CircleShape)
        .then(if (click != null) Modifier.clickable(onClick = click) else Modifier)
        .heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center, content = body)
}
@Composable fun DividerLine() = HorizontalDivider(color = Rule, thickness = .7.dp)
@Composable fun Heading(text: String) {
    Row(Modifier.padding(top = 21.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Txt(text, 18, strong = true)
        Spacer(Modifier.width(14.dp))
        DividerLine()
    }
}
@Composable fun Entry(label: String, value: String = "", icon: ImageVector? = null,
                      hint: String = "", action: (() -> Unit)? = null) {
    Column {
        Row(Modifier.fillMaxWidth().heightIn(min = 50.dp)
            .then(if (action != null) Modifier.clickable(onClick = action) else Modifier)
            .padding(vertical = 9.dp), verticalAlignment = Alignment.CenterVertically) {
            if (icon != null) {
                Icon(icon, null, Modifier.size(21.dp), tint = Accent)
                Spacer(Modifier.width(13.dp))
            }
            Column(Modifier.weight(1f)) {
                Txt(label)
                if (hint.isNotBlank()) Txt(hint, 13, Muted)
            }
            if (value.isNotBlank()) Txt(value, 14, Accent, Modifier.widthIn(max = 160.dp), lines = 2)
            if (action != null) Icon(Lucide.ChevronRight, null, Modifier.padding(start=6.dp).size(16.dp), tint = Muted)
        }
        DividerLine()
    }
}
@Composable fun Header(s: CompanionState) {
    val chat = s.page == Screen.CHAT
    val root = chat || s.page in lifeTabs || s.page == Screen.SETTINGS
    BoxWithConstraints(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 7.dp)) {
        val narrow = maxWidth < 360.dp || androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.25f
        Box(Modifier.align(Alignment.CenterStart)) {
            if (chat) Pill { Glyph(Lucide.ChartLine, "缓存监控") { s.go(Screen.CACHE) } }
            else if (!root) Pill { Glyph(Lucide.ArrowLeft, "返回") { s.back() } }
        }
        Box(Modifier.align(Alignment.Center)) {
            Pill(if (chat) ({ s.go(Screen.MODELS) }) else null) {
                Spacer(Modifier.width(if (narrow) 11.dp else 20.dp))
                Txt(s.page.label, if(narrow) 16 else 18, modifier=Modifier.widthIn(max=(this@BoxWithConstraints.maxWidth-146.dp).coerceAtLeast(0.dp)),
                    strong = !chat, lines=1)
                if (chat) Icon(Lucide.ChevronDown, null, Modifier.padding(start=6.dp).size(15.dp))
                Spacer(Modifier.width(if (narrow) 11.dp else 20.dp))
            }
        }
        Box(Modifier.align(Alignment.CenterEnd)) {
            when {
                chat -> Pill {
                    if (!narrow) Glyph(Lucide.Phone, "通话") { s.sheet=Sheet.VOICE }
                    Glyph(Lucide.EllipsisVertical, "回复选项") { s.openReplies() }
                }
                s.page == Screen.SETTINGS -> Pill { Glyph(Lucide.Server, "网关连接") { s.go(Screen.CONNECT) } }
                s.page == Screen.DIARY -> Pill { Glyph(Lucide.ALargeSmall, "阅读字体") { s.go(Screen.STYLE) } }
                s.page !in listOf(Screen.STYLE,Screen.CONNECT,Screen.HEALTH) ->
                    Pill { Glyph(Lucide.RefreshCw, "刷新") { s.loadPage() } }
            }
        }
    }
}

@Composable fun Tabs(s: CompanionState) {
    val focus = LocalFocusManager.current
    Row(Modifier.fillMaxWidth().height(45.dp), horizontalArrangement = Arrangement.SpaceEvenly) {
        listOf(Screen.CHAT to Lucide.MessageCircle, Screen.TODAY to Lucide.BookOpen,
            Screen.SETTINGS to Lucide.LayoutGrid).forEach { (screen, icon) ->
            val selected = screen == s.page || screen == Screen.TODAY && s.page in lifeTabs
            Box(Modifier.weight(1f).fillMaxHeight().clickable {
                focus.clearFocus()
                s.go(screen)
            }, Alignment.Center) {
                Box(Modifier.width(62.dp).height(32.dp).background(if (selected) Blush else Color.Transparent,
                    CircleShape), Alignment.Center) {
                    Icon(icon, if (screen == Screen.CHAT) "聊天" else screen.label, Modifier.size(21.dp), tint = Ink)
                }
            }
        }
    }
}

@Composable fun Cynthia(s: CompanionState) {
    val accent = palette[s.tint]
    val colors = lightColorScheme(primary = accent, onPrimary = Color.White, background = Paper,
        surface = Paper, onSurface = Ink, secondaryContainer = androidx.compose.ui.graphics.lerp(Paper, accent, .155f))
    val snackbar = remember { SnackbarHostState() }
    val lifecycle = LocalLifecycleOwner.current
    val ctx = androidx.compose.ui.platform.LocalContext.current
    DisposableEffect(lifecycle,s.page,s.api) {
        val observer=androidx.lifecycle.LifecycleEventObserver { _,event ->
            if (event==Lifecycle.Event.ON_RESUME) Alerts.chatVisible = s.page==Screen.CHAT && !s.demo
            if (event==Lifecycle.Event.ON_PAUSE) Alerts.chatVisible=false
        }
        lifecycle.lifecycle.addObserver(observer)
        onDispose { lifecycle.lifecycle.removeObserver(observer); Alerts.chatVisible=false }
    }
    val latestSeq = s.lines.lastOrNull()?.seq
    LaunchedEffect(lifecycle, s.api, s.page, latestSeq) {
        if (!s.demo && s.page == Screen.CHAT && latestSeq != null) {
            lifecycle.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) { Alerts.seen(ctx,latestSeq) }
        }
    }
    LaunchedEffect(s.session, s.reconnect, lifecycle) {
        lifecycle.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) { s.watch() }
    }
    LaunchedEffect(s.session, s.page, s.article) { if (s.ready) s.loadPage() }
    LaunchedEffect(s) { s.notices.collectLatest { snackbar.showSnackbar(it) } }
    BackHandler(s.page != Screen.CHAT || s.plus) { s.back() }
    MaterialTheme(colorScheme = colors) {
        CompositionLocalProvider(LocalArt provides ImageBitmap.imageResource(R.drawable.cameos),
            LocalTextStyle provides TextStyle(fontFamily = if (s.serif) face else FontFamily.SansSerif, color = Ink)) {
            Box(Modifier.fillMaxSize().background(Paper).safeDrawingPadding().imePadding()) {
                if (!s.ready) return@Box
                key(s.session) {
                    val keyboard = WindowInsets.ime.getBottom(androidx.compose.ui.platform.LocalDensity.current) > 0
                    Column(Modifier.fillMaxSize()) {
                        Header(s)
                        if (s.page == Screen.CHAT) {
                            Column(Modifier.weight(1f)) { Chat(s, keyboard) }
                        } else {
                            key(s.page, s.article) {
                                Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())
                                    .padding(horizontal=19.dp).padding(bottom = 24.dp)) {
                                    if (s.demo && s.page != Screen.CONNECT && s.page != Screen.STYLE)
                                        Txt("离线演示", 12, Accent, Modifier.align(Alignment.CenterHorizontally)
                                            .clickable { s.go(Screen.CONNECT) }.padding(3.dp))
                                    if (s.page in lifeTabs) LifeTabs(s)
                                    when (s.page) {
                                        Screen.TODAY, Screen.JOURNAL, Screen.DIARY, Screen.LOG,
                                        Screen.CONTACT, Screen.PLANS -> LifePage(s)
                                        Screen.CACHE -> CachePage(s)
                                        Screen.CONNECT -> Connection(s)
                                        else -> Preferences(s)
                                    }
                                }
                            }
                        }
                        if (!keyboard && (s.page == Screen.CHAT || s.page in lifeTabs || s.page == Screen.SETTINGS))
                            Tabs(s)
                    }
                    key(s.workingTurn,s.workingAttempt) { Approval(s) }
                    SnackbarHost(snackbar, Modifier.align(Alignment.BottomCenter))
                    s.sheet?.let {
                        ModalBottomSheet(onDismissRequest = { s.sheet = null }, containerColor = Paper,
                            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded=true)) {
                            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
                                .padding(horizontal=22.dp).padding(bottom=15.dp)) {
                                when (it) {
                                    Sheet.MOOD -> MoodSheet(s)
                                    Sheet.USAGE -> UsageSheet(s)
                                    Sheet.REPLIES -> ReplyOptions(s)
                                    Sheet.ACTIONS -> MessageActions(s)
                                    Sheet.VOICE -> VoiceSheet(s)
                                    Sheet.SEARCH -> SearchMessages(s)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
