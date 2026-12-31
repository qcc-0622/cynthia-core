package app.ccr.mobile

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.IndicationNodeFactory
import androidx.compose.foundation.interaction.InteractionSource
import androidx.compose.foundation.interaction.PressInteraction
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Paint
import androidx.compose.ui.graphics.drawscope.ContentDrawScope
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.node.DelegatableNode
import androidx.compose.ui.node.DrawModifierNode
import kotlinx.coroutines.launch

// Press feedback that dims the pressed element itself instead of painting a
// highlight rectangle, so it follows any shape and leaves no state behind.
object SoftPress : IndicationNodeFactory {
    override fun create(interactionSource: InteractionSource): DelegatableNode = SoftPressNode(interactionSource)
    override fun hashCode() = 0x50f7
    override fun equals(other: Any?) = other === this
}

private class SoftPressNode(private val source: InteractionSource) : Modifier.Node(), DrawModifierNode {
    private val alpha = Animatable(1f)
    private val paint = Paint()

    override fun onAttach() {
        coroutineScope.launch {
            // A reused node must not come back dimmed from an earlier press.
            alpha.snapTo(1f)
            val presses = mutableSetOf<PressInteraction.Press>()
            source.interactions.collect { interaction ->
                when (interaction) {
                    is PressInteraction.Press -> presses += interaction
                    is PressInteraction.Release -> presses -= interaction.press
                    is PressInteraction.Cancel -> presses -= interaction.press
                    else -> return@collect
                }
                val down = presses.isNotEmpty()
                launch { alpha.animateTo(if (down) .55f else 1f, tween(if (down) 70 else 180)) }
            }
        }
    }

    override fun ContentDrawScope.draw() {
        val a = alpha.value
        if (a >= .999f) { drawContent(); return }
        paint.alpha = a
        drawIntoCanvas { it.saveLayer(Rect(Offset.Zero, size), paint) }
        drawContent()
        drawIntoCanvas { it.restore() }
    }
}
