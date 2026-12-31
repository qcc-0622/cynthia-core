package app.ccr.mobile

import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class ConversationDetailsTest {
    private val card = """{"ask_id":"abc","options":["海边","山里"],"state":"open"}""".parse()

    @Test fun answersPreserveIdAndDistinguishFreeText() {
        assertEquals("B. 山里",card.choiceText(1))
        val picked = card.answerPayload("B. 山里")
        assertEquals("abc",picked.str("ask_id"))
        assertEquals(1L,picked.long("choice"))
        assertEquals(JsonNull,card.answerPayload("周末再说")["choice"])
    }

    @Test fun snapshotsAndLateReceipts() {
        val start = """{"tool_id":12,"label":"查天气","status":"started"}""".parse()
        val done = start.text("status","succeeded")
        val msg = buildJsonObject {
            put("id","m")
            put("ask",card)
            put("tools",JsonArray(listOf(start)))
            put("quote",QuoteRef("u",2,4,"花开").payload())
        }.line()
        assertEquals("花开",msg.quote.str("text"))
        assertEquals(card,msg.ask)
        assertEquals(listOf(done),msg.tools.upsertTool(done).upsertTool(done))
        assertTrue(empty.line().tools.isEmpty())
        assertTrue(empty.line().ask.isEmpty())
    }

    @Test fun reconnectOnlyShowsActiveGeneration() {
        val activity = """{"tools":[
            {"generation_id":"old","tool_id":1,"state":"completed"},
            {"generation_id":"new","tool_id":2,"state":"completed","audit_id":"private"},
            {"generation_id":"new","tool_id":3,"state":"in_flight"}
        ]}""".parse()
        val live = activity.runningTools("new")
        assertEquals(listOf(2L,3L),live.map { it.long("tool_id") })
        assertEquals(listOf("succeeded","started"),live.map { it.str("status") })
        assertFalse(live.first().containsKey("audit_id"))
        assertTrue(activity.runningTools("").isEmpty())
    }

    @Test fun toolDurationsRequireAllReceipts() {
        val timed = """{"status":"succeeded","duration_ms":780}""".parse()
        assertEquals("使用了 1 个工具 · 780 ms",toolSummary(listOf(timed)))
        assertEquals("使用了 2 个工具 · 待确认",toolSummary(listOf(timed,empty.text("status","unknown"))))
        assertEquals("使用了 1 个工具 · 有失败",toolSummary(listOf(empty.text("status","failed"))))
    }

    @Test fun quoteUsesUtf16AndOnlyVisibleText() {
        val raw = "🌷<heart>不引用</heart>窗边🌷"
        val line = Line("m","t",1,false,raw,1)
        val part = requireNotNull(line.quoteRef(ThoughtTag("heart"),"窗边🌷"))
        val payload = part.payload()
        assertEquals(raw.length.toLong(),payload.long("end"))
        assertEquals(4L,payload.long("end")-payload.long("start"))
        assertFalse("不引用" in payload.toString())
    }
}
