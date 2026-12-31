package app.ccr.mobile

/** Local presentation of explicitly tagged assistant text. Never changes a Line or an API payload. */
data class ThoughtText(val body: String, val notes: List<String> = emptyList(), val unfinished: Boolean = false) {
    val preview get() = body.ifBlank { if (notes.isEmpty()) "（空消息）" else "手写思考" }
}

private val validName = Regex("""[\p{L}_][\p{L}\p{N}_.-]{0,31}""")

fun thoughtName(input: String): String? {
    val value = input.trim().replace('＜','<').replace('＞','>')
    val name = if (value.startsWith('<') && value.endsWith('>')) value.substring(1,value.length-1) else value
    return name.takeIf { validName.matches(it) }
}

class ThoughtTag(val name: String) {
    init { require(validName.matches(name)) }
    internal val marker = Regex("[<＜](/?)" + Regex.escape(name) + "[>＞]", RegexOption.IGNORE_CASE)

    fun parse(raw: String, streaming: Boolean = false): ThoughtText {
        if ('<' !in raw && '＜' !in raw) return ThoughtText(raw)
        val body = StringBuilder()
        val notes = mutableListOf<String>()
        var cursor = 0
        var depth = 0
        var start = 0
        for (token in marker.findAll(raw)) {
            val pos = token.range.first
            val end = token.range.last + 1
            if (token.groupValues[1].isEmpty()) {
                if (depth++ == 0) {
                    body.append(raw, cursor, pos)
                    start = end
                }
            } else if (depth > 0 && --depth == 0) {
                if (!streaming) raw.substring(start,pos).trim().takeIf { it.isNotEmpty() }?.let(notes::add)
                cursor = end
            }
        }
        if (depth > 0) {
            // Keep a truncated reply recoverable without flashing the hidden text during streaming.
            if (!streaming) notes.add(raw.substring(start).trim().ifEmpty { "（未收到内容）" })
            return ThoughtText(body.toString().trim(),notes,true)
        }
        var end = raw.length
        if (streaming) {
            // Hold a possible split opening marker, including a single trailing '<'.
            val pos = maxOf(raw.lastIndexOf('<'),raw.lastIndexOf('＜'))
            if (pos >= cursor && end-pos <= name.length+1 && name.startsWith(raw.substring(pos+1),true)) end = pos
        }
        if (cursor == 0) return ThoughtText(raw.substring(0,end))
        body.append(raw,cursor,end)
        return ThoughtText(body.toString().trim(),notes)
    }
}

fun Line.present(tag: ThoughtTag?): ThoughtText =
    if (mine || tag == null) ThoughtText(body) else tag.parse(body)

fun String.livePreview(tag: ThoughtTag?): String {
    val text = tag?.parse(this,streaming=true) ?: ThoughtText(this)
    return text.body.ifBlank { if (text.unfinished) "正在思考…" else "…" }
}
