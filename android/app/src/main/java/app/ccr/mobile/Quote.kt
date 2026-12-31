package app.ccr.mobile

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.text.contextmenu.builder.item
import androidx.compose.foundation.text.contextmenu.data.TextContextMenuItem
import androidx.compose.foundation.text.contextmenu.data.TextContextMenuKeys
import androidx.compose.foundation.text.contextmenu.modifier.appendTextContextMenuComponents
import androidx.compose.foundation.text.contextmenu.modifier.filterTextContextMenuComponents
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.runtime.*
import kotlinx.serialization.json.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.Clipboard
import androidx.compose.ui.platform.LocalClipboard

/** A quoted span of a message. Offsets index the stored message body, not the rendered text. */
data class QuoteRef(val messageId: String, val start: Int, val end: Int, val text: String)

/** For each rendered character of [raw], the index of the body character it came from. */
internal fun ThoughtTag.sourceIndices(raw: String): IntArray {
    if ('<' !in raw && '＜' !in raw) return IntArray(raw.length) { it }
    val pieces = mutableListOf<IntRange>()
    var cursor = 0
    var depth = 0
    for (token in marker.findAll(raw)) {
        val pos = token.range.first
        val end = token.range.last + 1
        if (token.groupValues[1].isEmpty()) {
            if (depth++ == 0) pieces += cursor until pos
        } else if (depth > 0 && --depth == 0) cursor = end
    }
    if (depth == 0) {
        if (cursor == 0) return IntArray(raw.length) { it }
        pieces += cursor until raw.length
    }
    // parse() trims the joined body, so trim the index list the same way.
    val kept = pieces.flatMap { it.toList() }
    var from = 0
    var to = kept.size
    while (from < to && raw[kept[from]].isWhitespace()) from++
    while (to > from && raw[kept[to - 1]].isWhitespace()) to--
    return kept.subList(from, to).toIntArray()
}

/** Locates [selected] in the rendered text of this line and maps it back onto [Line.body]. */
fun Line.quoteRef(tag: ThoughtTag?, selected: String): QuoteRef? {
    if (selected.isEmpty()) return null
    val rendered = present(tag).body
    // The selection menu hands over text, not offsets; the first occurrence wins.
    val at = rendered.indexOf(selected)
    if (at < 0) return null
    val map = if (mine || tag == null) null else tag.sourceIndices(body).takeIf { it.size == rendered.length }
    val last = at + selected.length - 1
    val start = map?.get(at) ?: at
    val end = (map?.get(last) ?: last) + 1
    return QuoteRef(id, start, end, selected)
}

fun QuoteRef.payload(): Obj = buildJsonObject {
    put("source_message_id", messageId)
    put("text", text)
    put("start", start)
    put("end", end)
}

private object QuoteKey

// Lets the 引用 item reuse the selection's own copy action without touching the system clipboard.
private class QuoteClipboard(private val base: Clipboard) : Clipboard {
    var capture: ((String) -> Unit)? = null
    override suspend fun getClipEntry(): ClipEntry? = base.getClipEntry()
    override suspend fun setClipEntry(clipEntry: ClipEntry?) {
        val take = capture ?: return base.setClipEntry(clipEntry)
        capture = null
        val data = clipEntry?.clipData
        take(if (data != null && data.itemCount > 0) data.getItemAt(0).text?.toString().orEmpty() else "")
    }
    override val nativeClipboard get() = base.nativeClipboard
}

/** Selectable text whose selection menu offers 引用 next to the system copy. */
@Composable fun QuotableText(onQuote: (String) -> Unit, content: @Composable () -> Unit) {
    val base = LocalClipboard.current
    val clipboard = remember(base) { QuoteClipboard(base) }
    val copy = remember { arrayOfNulls<TextContextMenuItem>(1) }
    val quote by rememberUpdatedState(onQuote)
    Box(Modifier
        .filterTextContextMenuComponents { component ->
            if (component.key === TextContextMenuKeys.CopyKey && component is TextContextMenuItem) copy[0] = component
            true
        }
        .appendTextContextMenuComponents {
            item(QuoteKey, "引用") {
                val action = copy[0]
                if (action != null) {
                    clipboard.capture = { text -> if (text.isNotBlank()) quote(text) }
                    action.onClick(this)
                    clipboard.capture = null
                }
                close()
            }
        }) {
        CompositionLocalProvider(LocalClipboard provides clipboard) {
            SelectionContainer { content() }
        }
    }
}
