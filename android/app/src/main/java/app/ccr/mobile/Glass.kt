package app.ccr.mobile

import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.runtime.Composable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.unit.dp
import dev.chrisbanes.haze.HazeState
import dev.chrisbanes.haze.HazeTint
import dev.chrisbanes.haze.hazeEffect
import dev.chrisbanes.haze.hazeSource

/** Non-null only while the 液态玻璃 option is on. */
val LocalHaze = staticCompositionLocalOf<HazeState?> { null }

private val blurSupported get() = Build.VERSION.SDK_INT >= Build.VERSION_CODES.S

/** Marks the chat content as what the glass surfaces blur. */
@Composable fun Modifier.glassSource(): Modifier {
    val haze = LocalHaze.current ?: return this
    return hazeSource(haze)
}

/**
 * Fill for floating chrome (input bar, header pills). Opaque by default. With glass on it is a
 * real backdrop blur with a flat tint on API 31+, and a flat translucent fill below that. No
 * gradients, inner highlights or glow.
 */
@Composable fun Modifier.glassFill(shape: Shape, color: Color = Card): Modifier {
    val haze = LocalHaze.current ?: return background(color, shape)
    if (!blurSupported) return background(color.copy(alpha = .86f), shape)
    val paper = Paper
    return clip(shape).hazeEffect(haze) {
        blurRadius = 20.dp
        noiseFactor = 0f
        backgroundColor = paper
        tints = listOf(HazeTint(color.copy(alpha = .6f)))
    }
}

/** Bubbles never blur: with glass on they get a flat fill of at least 0.85 alpha. */
@Composable fun bubbleFill(color: Color): Color = if (LocalHaze.current != null) color.copy(alpha = .88f) else color
