package app.ccr.mobile

import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.*
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.*
import androidx.compose.ui.window.*
import com.composables.icons.lucide.*
import kotlin.math.roundToInt
import kotlinx.coroutines.*

private const val PHOTO_MS = 350
private const val CORNER_DP = 8f
private data class Photo(val bytes: ByteArray, val preview: ImageBitmap)

private fun decode(bytes: ByteArray, thumbnail: Boolean): ImageBitmap {
    val options = BitmapFactory.Options().apply { inJustDecodeBounds=true }
    BitmapFactory.decodeByteArray(bytes,0,bytes.size,options)
    require(options.outWidth in 1..1600 && options.outHeight in 1..1600)
    options.inJustDecodeBounds=false
    options.inSampleSize = 1
    if (thumbnail) {
        while (maxOf(options.outWidth,options.outHeight)/options.inSampleSize > 800)
            options.inSampleSize *= 2
    }
    return requireNotNull(BitmapFactory.decodeByteArray(bytes,0,bytes.size,options)).asImageBitmap()
}

@Composable fun PhotoThumbnail(s: CompanionState, line: Line? = null, draft: Obj? = null,
                               inSheet: Boolean = false) {
    var photo by remember(line?.turn,draft) { mutableStateOf<Photo?>(null) }
    var retry by remember { mutableIntStateOf(0) }
    var failed by remember { mutableStateOf(false) }
    LaunchedEffect(line?.turn,draft,retry) {
        failed=false
        try {
            val file = draft ?: s.file(requireNotNull(line))
            photo = withContext(Dispatchers.Default) {
                require(file.str("mime") == "image/jpeg")
                val data = file.str("data")
                require(data.length in 1..174764)
                val bytes = Base64.decode(data,Base64.DEFAULT)
                Photo(bytes,decode(bytes,true))
            }
        } catch (e: Exception) {
            ensureActive()
            failed=true
        }
    }
    val loaded = photo
    val preview = loaded?.preview
    val modifier = when {
        draft != null -> Modifier.size(60.dp)
        inSheet -> Modifier.width(232.dp).height(228.dp)
        else -> Modifier.width(158.dp).height(142.dp)
    }.clip(RoundedCornerShape(CORNER_DP.dp))
    if (loaded == null || preview == null) {
        Box(modifier.background(Rule).then(if (failed) Modifier.clickable { retry++ } else Modifier),
            contentAlignment=Alignment.Center) {
            Txt(if (failed) "重试" else "图片…",13,Muted)
        }
        return
    }
    var origin by remember { mutableStateOf(Rect.Zero) }
    var showing by remember(loaded) { mutableStateOf(false) }
    Image(preview, if (draft == null) "图片缩略图" else "草稿图片", modifier
        .onGloballyPositioned { origin = Rect(it.positionOnScreen(), it.size.toSize()) }
        .combinedClickable(onClickLabel="放大图片",onClick={ if (!origin.isEmpty) showing=true },
            onLongClick=if (inSheet || line == null) null else ({ s.actions(line) })),
        contentScale=ContentScale.Crop)
    if (showing) PhotoViewer(loaded,origin) { showing=false }
}

// Screen coordinates keep the same source rect even when a modal sheet owns the thumbnail.
@Composable private fun PhotoViewer(photo: Photo, origin: Rect, closed: () -> Unit) {
    var open by remember { mutableStateOf(true) }
    val zoom = remember { Animatable(0f) }
    var full by remember { mutableStateOf(photo.preview) }
    var fit by remember { mutableStateOf(false) }
    val framing by animateFloatAsState(if (fit) 1f else 0f,tween(230))
    LaunchedEffect(photo) {
        full = withContext(Dispatchers.Default) { decode(photo.bytes,false) }
    }
    Dialog(onDismissRequest={ open=false },properties=DialogProperties(
        usePlatformDefaultWidth=false,decorFitsSystemWindows=false)) {
        val window = (LocalView.current.parent as? DialogWindowProvider)?.window
        SideEffect {
            window?.setDimAmount(0f)
            window?.setWindowAnimations(0)
        }
        var screen by remember { mutableStateOf(Rect.Zero) }
        LaunchedEffect(open,screen.isEmpty) {
            if (screen.isEmpty) return@LaunchedEffect
            zoom.animateTo(if (open) 1f else 0f,tween(PHOTO_MS,easing=LinearOutSlowInEasing))
            if (!open) closed()
        }
        Box(Modifier.fillMaxSize()
            .onGloballyPositioned { screen=Rect(it.positionOnScreen(),it.size.toSize()) }
            .drawBehind { drawRect(Color.Black,alpha=zoom.value) }
            .clickable(interactionSource=null,indication=null,onClickLabel="收起图片") { open=false }) {
            if (!screen.isEmpty) {
                val t = zoom.value
                val ratio = minOf(screen.width/full.width, screen.height/full.height)
                val wholeSize = Size(full.width*ratio,full.height*ratio)
                val whole = Rect(screen.center-wholeSize.center,wholeSize)
                val bounds = lerp(origin,lerp(screen,whole,framing),t).translate(-screen.topLeft)
                Image(full,"全屏图片", Modifier.offset { bounds.topLeft.round() }
                    .layout { measurable,_ ->
                        val item = measurable.measure(Constraints.fixed(
                            bounds.width.roundToInt().coerceAtLeast(1), bounds.height.roundToInt().coerceAtLeast(1)))
                        layout(item.width,item.height) { item.place(0,0) }
                    }.clip(RoundedCornerShape((CORNER_DP*(1f-t)).dp)),
                    contentScale=ContentScale.Crop)
                Row(Modifier.fillMaxWidth().safeDrawingPadding().padding(12.dp)
                    .graphicsLayer { alpha=((zoom.value-.65f)/.35f).coerceIn(0f,1f) },
                    horizontalArrangement=Arrangement.SpaceBetween) {
                    Box(Modifier.background(Color.Black.copy(alpha=.48f),CircleShape)) {
                        Glyph(Lucide.X,"关闭图片",color=Color.White) { open=false }
                    }
                    Box(Modifier.background(Color.Black.copy(alpha=.48f),CircleShape)) {
                        Glyph(if (fit) Lucide.Maximize else Lucide.Minimize,
                            if (fit) "铺满屏幕" else "查看完整图片",color=Color.White) { fit=!fit }
                    }
                }
            }
        }
    }
}
