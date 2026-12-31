@file:OptIn(ExperimentalMaterial3Api::class)
package app.ccr.mobile

import androidx.compose.animation.*
import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.*
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.draw.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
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
        val bars = SystemBarStyle.auto(android.graphics.Color.TRANSPARENT, android.graphics.Color.TRANSPARENT)
        enableEdgeToEdge(statusBarStyle = bars, navigationBarStyle = bars)
        setContent { Cynthia(state) }
    }
}

// Lotus palette: tokens map onto the Material color scheme so light and dark share one set of names.
val Ink: Color @Composable @ReadOnlyComposable get() = MaterialTheme.colorScheme.onSurface
val Muted: Color @Composable @ReadOnlyComposable get() = MaterialTheme.colorScheme.onSurfaceVariant
val Paper: Color @Composable @ReadOnlyComposable get() = MaterialTheme.colorScheme.background
val Card: Color @Composable @ReadOnlyComposable get() = MaterialTheme.colorScheme.surface
val Rule: Color @Composable @ReadOnlyComposable get() = MaterialTheme.colorScheme.outlineVariant
val LotusLight = lightColorScheme(
    primary = Color(0xff975569), onPrimary = Color.White,
    background = Color(0xffeceef2), onBackground = Color(0xff2b3140),
    surface = Color(0xfff6f7f9), onSurface = Color(0xff2b3140),
    surfaceVariant = Color(0xffe3e6ec), onSurfaceVariant = Color(0xff545c6c),
    secondaryContainer = Color(0xffeddfe6), onSecondaryContainer = Color(0xff2b3140),
    tertiaryContainer = Color(0xffe7ece9), onTertiaryContainer = Color(0xff2b3140),
    outline = Color(0xff747c8c), outlineVariant = Color(0xffd4d9e1),
    error = Color(0xffa04a4e),
    surfaceContainerLowest = Color(0xfff6f7f9), surfaceContainerLow = Color(0xfff6f7f9),
    surfaceContainer = Color(0xfff6f7f9), surfaceContainerHigh = Color(0xfff6f7f9),
    surfaceContainerHighest = Color(0xffe3e6ec),
)
val LotusDark = darkColorScheme(
    primary = Color(0xffdba3b6), onPrimary = Color(0xff2a1c22),
    background = Color(0xff191c23), onBackground = Color(0xffe4e7ee),
    surface = Color(0xff242833), onSurface = Color(0xffe4e7ee),
    surfaceVariant = Color(0xff2e333e), onSurfaceVariant = Color(0xffa2a9b8),
    secondaryContainer = Color(0xff3a2d36), onSecondaryContainer = Color(0xffe4e7ee),
    tertiaryContainer = Color(0xff263029), onTertiaryContainer = Color(0xffe4e7ee),
    outline = Color(0xff7c8596), outlineVariant = Color(0xff333845),
    error = Color(0xffe8a0a3),
    surfaceContainerLowest = Color(0xff242833), surfaceContainerLow = Color(0xff242833),
    surfaceContainer = Color(0xff242833), surfaceContainerHigh = Color(0xff242833),
    surfaceContainerHighest = Color(0xff2e333e),
)
// Bubbles and cards use 8dp; the input bar and icon buttons stay round.
val LotusShapes = Shapes(extraSmall = RoundedCornerShape(4.dp), small = RoundedCornerShape(8.dp),
    medium = RoundedCornerShape(8.dp), large = RoundedCornerShape(8.dp), extraLarge = RoundedCornerShape(8.dp))
// Titles keep the bundled serif. Body and bubbles use the system CJK sans
// (Noto Sans CJK on AOSP, the vendor font on vivo), which adds nothing to the APK.
val face = FontFamily(Font(R.font.ccr_serif))
val bodyFace = FontFamily.SansSerif
private fun Typography.withFamily(family: FontFamily) = Typography(
    displayLarge = displayLarge.copy(fontFamily=family),
    displayMedium = displayMedium.copy(fontFamily=family),
    displaySmall = displaySmall.copy(fontFamily=family),
    headlineLarge = headlineLarge.copy(fontFamily=family),
    headlineMedium = headlineMedium.copy(fontFamily=family),
    headlineSmall = headlineSmall.copy(fontFamily=family),
    titleLarge = titleLarge.copy(fontFamily=family),
    titleMedium = titleMedium.copy(fontFamily=family),
    titleSmall = titleSmall.copy(fontFamily=family),
    bodyLarge = bodyLarge.copy(fontFamily=family),
    bodyMedium = bodyMedium.copy(fontFamily=family),
    bodySmall = bodySmall.copy(fontFamily=family),
    labelLarge = labelLarge.copy(fontFamily=family),
    labelMedium = labelMedium.copy(fontFamily=family),
    labelSmall = labelSmall.copy(fontFamily=family))
val Accent: Color @Composable get() = MaterialTheme.colorScheme.primary
val Blush: Color @Composable get() = MaterialTheme.colorScheme.secondaryContainer
val LocalArt = staticCompositionLocalOf<ImageBitmap> { error("No art") }

// Heights of the floating chrome that overlays page content, so lists can pad
// themselves and notices can sit above the input bar.
class Chrome {
    var top by mutableStateOf(0.dp)
    var bottom by mutableStateOf(0.dp)
    var questionHeight by mutableStateOf(0.dp)
}
val LocalChrome = staticCompositionLocalOf { Chrome() }

@Composable fun Art(index: Int, modifier: Modifier) {
    val custom = LocalAvatars.current[index]
    if (custom != null) {
        androidx.compose.foundation.Image(custom,null,Modifier.clip(CircleShape).then(modifier))
        return
    }
    val image = LocalArt.current
    val pos = when (index) {
        0 -> IntOffset(83, 61)
        1 -> IntOffset(672, 61)
        2 -> IntOffset(0, 627)
        else -> IntOffset(627, 627)
    }
    val side = if (index < 2) 490 else 627
    // Clip before the caller's modifiers so press feedback follows the circle.
    Canvas(if (index < 2) Modifier.clip(CircleShape).then(modifier) else modifier) {
        drawImage(image, srcOffset = pos, srcSize = IntSize(side, side),
            dstSize = IntSize(size.width.toInt(), size.height.toInt()))
    }
}

@Composable fun Txt(text: String, sp: Int = 16, color: Color = Ink,
                    modifier: Modifier = Modifier, strong: Boolean = false,
                    lines: Int = Int.MAX_VALUE, italic: Boolean = false, family: FontFamily? = null) {
    Text(text, modifier, color, fontSize = sp.sp, fontStyle = if (italic) FontStyle.Italic else FontStyle.Normal,
        fontFamily = family,
        fontWeight = if (strong) FontWeight.SemiBold else FontWeight.Normal,
        lineHeight = (sp * 1.47f).sp, maxLines = lines, overflow = TextOverflow.Ellipsis)
}
@Composable fun Glyph(icon: ImageVector, name: String, dp: Int = 21, color: Color = Ink, click: () -> Unit) {
    Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = name, onClick = click), Alignment.Center) {
        Icon(icon, name, Modifier.size(dp.dp), tint = color)
    }
}
@Composable fun Pill(click: (() -> Unit)? = null, body: @Composable RowScope.() -> Unit) {
    // Opaque so messages scrolling underneath never show through; a hairline replaces the tinted glow.
    Row(Modifier.glassFill(CircleShape).border(1.dp, Rule, CircleShape).clip(CircleShape)
        .then(if (click != null) Modifier.clickable(onClick = click) else Modifier)
        .heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center, content = body)
}
@Composable fun DividerLine() = HorizontalDivider(color = Rule, thickness = .7.dp)
@Composable fun Heading(text: String) {
    Row(Modifier.padding(top = 21.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Txt(text, 18, strong = true, family = face)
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
@Composable fun Header(s: CompanionState, page: Screen, modifier: Modifier = Modifier) {
    val chat = page == Screen.CHAT
    val root = chat || page in lifeTabs || page == Screen.SETTINGS
    BoxWithConstraints(modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 7.dp)) {
        val narrow = maxWidth < 360.dp || androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.25f
        Box(Modifier.align(Alignment.CenterStart)) {
            if (chat) Pill { Glyph(Lucide.ChartLine, "缓存监控") { s.go(Screen.CACHE) } }
            else if (!root) Pill { Glyph(Lucide.ArrowLeft, "返回") { s.back() } }
        }
        Box(Modifier.align(Alignment.Center)) {
            Pill(if (chat) ({ s.go(Screen.MODELS) }) else null) {
                Spacer(Modifier.width(if (narrow) 11.dp else 20.dp))
                Txt(if (chat) s.assistantName else page.label, if(narrow) 16 else 18, modifier=Modifier.widthIn(max=(this@BoxWithConstraints.maxWidth-146.dp).coerceAtLeast(0.dp)),
                    strong = !chat, lines=1, family = face)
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
                page == Screen.SETTINGS -> Pill { Glyph(Lucide.Server, "网关连接") { s.go(Screen.CONNECT) } }
                page == Screen.DIARY -> Pill { Glyph(Lucide.ALargeSmall, "阅读字体") { s.go(Screen.STYLE) } }
                page !in listOf(Screen.STYLE,Screen.CONNECT,Screen.HEALTH) ->
                    Pill { Glyph(Lucide.RefreshCw, "刷新") { s.loadPage() } }
            }
        }
    }
}

private fun Screen.tab() = when (this) {
    Screen.CHAT -> 0
    in lifeTabs -> 1
    Screen.SETTINGS -> 2
    else -> -1
}

@Composable fun Modifier.movingSelection(index: Int, count: Int): Modifier {
    val position by animateFloatAsState(index.toFloat(), tween(260, easing=FastOutSlowInEasing))
    val color = Blush
    return drawBehind {
        val slot = size.width / count
        val w = slot
        val h = size.height
        val centerX = (position+.5f)*slot
        drawRoundRect(color,Offset(centerX-w/2f,(size.height-h)/2f), Size(w,h), CornerRadius(h/2f))
    }
}

@Composable private fun Tabs(s: CompanionState) {
    val focus = LocalFocusManager.current
    val index = s.rootPage.tab()
    val position by animateFloatAsState(index.toFloat(), tween(300, easing=FastOutSlowInEasing))
    val items = listOf(Screen.CHAT to Lucide.MessageCircle, Screen.TODAY to Lucide.BookOpen,
        Screen.SETTINGS to Lucide.LayoutGrid)
    fun DrawScope.capsule(color: Color, blend: BlendMode) {
        val slot = size.width / items.size
        val gap = 3.dp.toPx()
        val stretch = minOf(position,items.lastIndex-position,kotlin.math.abs(index-position))
            .coerceIn(0f,.5f) * slot * .46f
        val left = position * slot + gap - if (position > index) stretch else 0f
        val h = 38.dp.toPx()
        drawRoundRect(color,Offset(left,(size.height-h)/2f),Size(slot-2*gap+stretch,h),
            CornerRadius(h/2f),blendMode=blend)
    }
    val ink = Ink
    val card = Card
    Box(Modifier.fillMaxWidth().padding(top=2.dp,bottom=4.dp), contentAlignment=Alignment.Center) {
        Row(Modifier.width(232.dp).height(52.dp)
            .background(card,CircleShape).border(1.dp,Rule,CircleShape)
            .padding(horizontal=8.dp)
            .drawBehind { capsule(ink,BlendMode.SrcOver) }
            // Only the parts of each icon under the moving capsule turn white.
            .graphicsLayer { compositingStrategy=CompositingStrategy.Offscreen }
            .drawWithContent {
                drawContent()
                capsule(card,BlendMode.SrcAtop)
            }) {
            items.forEachIndexed { i, (screen, icon) ->
                val selected = i == index
                val scale by animateFloatAsState(if (selected) 1.06f else 1f,tween(200))
                Box(Modifier.weight(1f).fillMaxHeight().selectable(selected, role=Role.Tab,
                    interactionSource=null,indication=null) {
                    focus.clearFocus()
                    s.go(screen)
                }, Alignment.Center) {
                    Icon(icon, if (screen == Screen.CHAT) "聊天" else screen.label,
                        Modifier.size(21.dp).graphicsLayer { scaleX=scale; scaleY=scale },
                        tint=Ink)
                }
            }
        }
    }
}

private fun AnimatedContentTransitionScope<Screen>.pageMotion(): ContentTransform {
    val from = initialState.tab()
    val to = targetState.tab()
    val direction = when {
        from == 1 && to == 1 -> lifeTabs.indexOf(targetState).compareTo(lifeTabs.indexOf(initialState))
        else -> to.compareTo(from)
    }
    val enter = slideInHorizontally(tween(255, easing=LinearOutSlowInEasing)) { direction*it/12 } +
        fadeIn(tween(190, delayMillis=12, easing=LinearEasing))
    val exit = slideOutHorizontally(tween(150)) { -direction*it/20 } + fadeOut(tween(140, easing=LinearEasing))
    return (enter togetherWith exit).using(null)
}

private const val PUSH_MS = 350
private const val RETREAT_PX = 90

// Each opaque page sits above a black base. Only the lower layer dims.
private fun AnimatedContentTransitionScope<Screen?>.stackMotion(back: Boolean, depth: Int): ContentTransform {
    val enter = if (back) slideInHorizontally(tween(PUSH_MS)) { -RETREAT_PX } +
        fadeIn(tween(PUSH_MS), initialAlpha=.75f)
    else slideInHorizontally(tween(PUSH_MS)) { it }
    val exit = if (back) slideOutHorizontally(tween(PUSH_MS)) { it }
    else slideOutHorizontally(tween(PUSH_MS)) { -RETREAT_PX } +
        fadeOut(tween(PUSH_MS),targetAlpha=.75f)
    return (enter togetherWith exit).apply { targetContentZIndex=depth.toFloat() }.using(null)
}

@Composable private fun Pages(s: CompanionState, keyboard: Boolean) {
    val list = rememberLazyListState()
    val expanded = remember(s.thoughtTag) { mutableStateMapOf<String, Boolean>() }
    val scrolls = remember { mutableMapOf<Screen, ScrollState>() }
    val detail = s.page.takeIf { it.tab() < 0 }
    val stack = updateTransition(detail, label="页面层级")
    val chrome = LocalChrome.current
    val density = androidx.compose.ui.platform.LocalDensity.current
    val haze = dev.chrisbanes.haze.rememberHazeState()
    CompositionLocalProvider(LocalHaze provides haze.takeIf { s.glass }) {
    Box(Modifier.fillMaxSize().clipToBounds().background(Color.Black)) {
        stack.AnimatedContent(Modifier.fillMaxSize(),
            transitionSpec={ stackMotion(s.returning || targetState == null,s.depth) }) { child ->
            val visible = child == detail
            Box(Modifier.fillMaxSize().background(Paper)
                .then(if (visible) Modifier else Modifier.clearAndSetSemantics {})) {
                if (child == null) {
                    AnimatedContent(s.rootPage, Modifier.fillMaxSize(),
                        transitionSpec={ pageMotion() },
                        contentKey={ if (it in lifeTabs) Screen.TODAY else it }, label="底部导航") { page ->
                        Box(Modifier.fillMaxSize().then(if (page == s.rootPage) Modifier
                            else Modifier.clearAndSetSemantics {})) {
                            if (page == Screen.CHAT) {
                                Chat(s,keyboard,list,expanded)
                                Column(Modifier.align(Alignment.TopCenter).fillMaxWidth()
                                    .onSizeChanged { chrome.top = with(density) { it.height.toDp() } }) {
                                    StatusBand()
                                    Header(s,page)
                                    SyncNotice(s)
                                }
                            } else Column(Modifier.fillMaxSize()) {
                                StatusBand()
                                Header(s,page)
                                PageBody(s,page,scrolls,chrome.bottom)
                            }
                        }
                    }
                    // Input bar and bottom navigation float over the page.
                    Column(Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                        .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.ime))
                        .onSizeChanged { chrome.bottom = with(density) { it.height.toDp() } }) {
                        AnimatedVisibility(s.rootPage == Screen.CHAT,
                            enter=fadeIn(tween(190)), exit=fadeOut(tween(140))) {
                            if (s.showingQuestion) Spacer(Modifier.height(chrome.questionHeight + 8.dp))
                            else ChatDock(s,keyboard)
                        }
                        AnimatedVisibility(!keyboard,
                            enter=expandVertically(tween(195))+fadeIn(tween(160)),
                            exit=shrinkVertically(tween(150))+fadeOut(tween(110))) { Tabs(s) }
                    }
                } else Column(Modifier.fillMaxSize().imePadding()) {
                    StatusBand()
                    Header(s,child)
                    PageBody(s,child,scrolls,0.dp,Modifier.navigationBarsPadding())
                }
            }
        }
        // Prevent taps from landing on a page that is sliding away.
        if (stack.isRunning || stack.currentState != stack.targetState) {
            Box(Modifier.matchParentSize().pointerInput(Unit) {
                awaitPointerEventScope { while (true) awaitPointerEvent().changes.forEach { it.consume() } }
            })
        }
    }
    }
}

// A flat strip behind the status bar keeps the system icons readable over scrolled content.
@Composable fun StatusBand() {
    Box(Modifier.fillMaxWidth().windowInsetsTopHeight(WindowInsets.statusBars).background(Paper))
}

@Composable private fun ColumnScope.PageBody(s: CompanionState, page: Screen,
                                             scrolls: MutableMap<Screen, ScrollState>,
                                             bottom: Dp, modifier: Modifier = Modifier) {
    key(if (page == Screen.DIARY) s.article else "") {
        val scroll = if (page == Screen.DIARY) rememberScrollState()
            else scrolls.getOrPut(page) { ScrollState(0) }
        Column(Modifier.weight(1f).fillMaxWidth().then(modifier).verticalScroll(scroll)
            .padding(horizontal=19.dp).padding(bottom=24.dp + bottom)) {
            when (page) {
                in lifeTabs -> {
                    LifeTabs(s,page)
                    AnimatedContent(page, transitionSpec={ pageMotion() }, label="生活分页") { section ->
                        Column(Modifier.fillMaxWidth()) { LifePage(s,section) }
                    }
                }
                Screen.DIARY, Screen.CONTACT -> LifePage(s,page)
                Screen.CACHE -> CachePage(s)
                Screen.CONNECT -> Connection(s)
                else -> Preferences(s,page)
            }
        }
    }
}

// One quiet notice pill above the input bar. Each notice fades in, stays
// about 2.5 seconds and fades out; a newer one replaces it.
@Composable private fun Notice(s: CompanionState, modifier: Modifier) {
    var text by remember { mutableStateOf("") }
    var shown by remember { mutableStateOf(false) }
    LaunchedEffect(s) {
        s.notices.collectLatest {
            if (shown) { shown = false; kotlinx.coroutines.delay(150) }
            text = it
            shown = true
            kotlinx.coroutines.delay(2500)
            shown = false
        }
    }
    val chrome = LocalChrome.current
    val density = androidx.compose.ui.platform.LocalDensity.current
    val floor = if (s.page.tab() >= 0) chrome.bottom
        else with(density) { WindowInsets.navigationBars.union(WindowInsets.ime).getBottom(this).toDp() }
    AnimatedVisibility(shown, modifier.padding(start=24.dp, end=24.dp, bottom=floor + 12.dp),
        enter=fadeIn(tween(180)), exit=fadeOut(tween(220))) {
        Txt(text, 14, Ink, Modifier.background(Card, CircleShape).border(1.dp, Rule, CircleShape)
            .padding(horizontal=16.dp, vertical=9.dp)
            .semantics { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite }, lines=3)
    }
}

@Composable fun Cynthia(s: CompanionState) {
    val colors = if (androidx.compose.foundation.isSystemInDarkTheme()) LotusDark else LotusLight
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
    BackHandler(s.page != Screen.CHAT || s.plus) { s.back() }
    val family = if (s.serif) face else bodyFace
    MaterialTheme(colorScheme = colors, shapes = LotusShapes, typography = remember(family) { Typography().withFamily(family) }) {
        CompositionLocalProvider(LocalArt provides ImageBitmap.imageResource(R.drawable.cameos),
            LocalChrome provides remember { Chrome() },
            LocalAvatars provides rememberAvatars(s),
            LocalIndication provides SoftPress,
            LocalTextStyle provides TextStyle(fontFamily = family, color = Ink)) {
            Box(Modifier.fillMaxSize().background(Paper)
                .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal))) {
                if (!s.ready) return@Box
                key(s.session) {
                    val keyboard = WindowInsets.ime.getBottom(androidx.compose.ui.platform.LocalDensity.current) > 0
                    Box(if (s.showingQuestion) Modifier.clearAndSetSemantics {} else Modifier) {
                        Pages(s,keyboard)
                    }
                    QuestionLayer(s,keyboard)
                    key(s.workingTurn,s.workingAttempt) { Approval(s) }
                    Notice(s, Modifier.align(Alignment.BottomCenter))
                    s.sheet?.let {
                        ModalBottomSheet(onDismissRequest = { s.sheet = null }, containerColor = Paper,
                            shape = RoundedCornerShape(topStart = 8.dp, topEnd = 8.dp),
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
