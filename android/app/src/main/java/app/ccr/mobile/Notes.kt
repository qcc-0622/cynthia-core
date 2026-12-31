package app.ccr.mobile

import androidx.compose.animation.*
import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.material3.Icon
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import com.composables.icons.lucide.*
import kotlin.math.sin

internal const val NOTE_ENTER_MS = 275

internal val NoteTarget = 24.dp
enum class NoteKind(val action: String, val heading: String) {
    Summary("思考摘要", "思考摘要"),
    Heart("手写思考", "心声")
}

private fun outline(kind: NoteKind) = Path().apply {
    if (kind == NoteKind.Heart) {
        moveTo(12f, 21f)
        cubicTo(10f, 19.4f, 2.3f, 14.4f, 2.3f, 8.8f)
        cubicTo(2.3f, 3.5f, 8.3f, 1.5f, 12f, 6.6f)
        cubicTo(15.7f, 1.5f, 21.7f, 3.5f, 21.7f, 8.8f)
        cubicTo(21.7f, 14.4f, 14f, 19.4f, 12f, 21f)
    } else {
        moveTo(12f, 1.7f)
        cubicTo(13.5f, 8.6f, 15.4f, 10.5f, 22.3f, 12f)
        cubicTo(15.4f, 13.5f, 13.5f, 15.4f, 12f, 22.3f)
        cubicTo(10.5f, 15.4f, 8.6f, 13.5f, 1.7f, 12f)
        cubicTo(8.6f, 10.5f, 10.5f, 8.6f, 12f, 1.7f)
    }
    close()
}

@Composable fun NoteMark(kind: NoteKind, open: Boolean, surface: Color, toggle: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val press by animateFloatAsState(if (pressed) .84f else 1f, tween(if (pressed) 65 else 135))
    val progress by animateFloatAsState(if (open) 1f else 0f, tween(if (open) 260 else 195))
    val ink = Accent
    val path = remember(kind) { outline(kind) }
    val label = (if (open) "收起" else "展开") + kind.action
    Canvas(Modifier.size(NoteTarget)
        .clickable(interactionSource=source, indication=null, onClickLabel=label,
            role=Role.Button, onClick=toggle)
        .semantics {
            contentDescription = kind.heading
            stateDescription = if (open) "已展开" else "已收起"
        }.padding(if (kind == NoteKind.Summary) 4.dp else 5.dp)) {
        val t = progress
        val pulse = sin(t * Math.PI).toFloat()
        val factor = size.minDimension / 24f * press * (1f + .16f * pulse)
        translate(center.x, center.y) {
            rotate(if (kind == NoteKind.Summary) t * 90f else 0f, Offset.Zero) {
                scale(factor, factor, Offset.Zero) {
                    translate(-12f,-12f) {
                        // Interrupt the bubble border only within the outline of this mark.
                        drawPath(path, surface)
                        drawPath(path, ink, alpha=.92f*t)
                        drawPath(path, ink, alpha=.8f+.2f*t,
                            style=Stroke(width=1.75f,join=StrokeJoin.Round))
                    }
                }
            }
        }
    }
}

@Composable fun InlineNote(kind: NoteKind, open: Boolean, notes: List<String>,
                           unfinished: Boolean = false, solid: Boolean = false, toggle: () -> Unit) {
    AnimatedVisibility(visible=open,
        enter=expandVertically(tween(NOTE_ENTER_MS, easing=FastOutSlowInEasing), expandFrom=Alignment.Top) +
            fadeIn(tween(170, delayMillis=38)) + slideInVertically(tween(245)) { -minOf(it/5,16) },
        exit=shrinkVertically(tween(210), shrinkTowards=Alignment.Top) + fadeOut(tween(140))) {
        val accent = Accent
        val body = remember(notes) { notes.joinToString("\n\n") }
        val card = Card
        Column(Modifier.padding(start=7.dp,top=3.dp,end=14.dp,bottom=2.dp)
            .then(if (solid) Modifier.background(card, androidx.compose.foundation.shape.RoundedCornerShape(8.dp)) else Modifier)
            .clickable(interactionSource=null, indication=null, role=Role.Button,
                onClickLabel="折叠" + kind.heading, onClick=toggle)
            .drawBehind {
                val x = 3.dp.toPx()
                val y = 14.dp.toPx()
                drawLine(accent.copy(alpha=.32f),Offset(x,0f),Offset(x,size.height-4.dp.toPx()),
                    strokeWidth=1.dp.toPx(),cap=StrokeCap.Round)
                drawCircle(accent,2.dp.toPx(),Offset(x,y))
            }.padding(start=15.dp)) {
            Row(Modifier.heightIn(min=28.dp),verticalAlignment=Alignment.CenterVertically) {
                Txt(kind.heading + if (unfinished) " · 标签未闭合" else "",13,accent,strong=true)
                Icon(Lucide.ChevronUp,null,Modifier.padding(start=5.dp).size(13.dp),tint=accent)
            }
            Txt(body,15,Muted,Modifier.padding(bottom=2.dp))
        }
    }
}
