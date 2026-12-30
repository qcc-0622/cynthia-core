package app.ccr.mobile

import org.junit.Assert.*
import org.junit.Test

class ThoughtTest {
    private val tag = ThoughtTag("heart")

    @Test fun notesBeforeBetweenAndAfter() {
        val raw = "<heart>一\n二</heart>早＜heart＞三＜/heart＞安<HEART>四</HEART>"
        assertEquals(ThoughtText("早安",listOf("一\n二","三","四")),tag.parse(raw))
        assertEquals("手写思考",tag.parse("<heart>只写了心声</heart>").preview)
        assertEquals("原文 <x> 不变",tag.parse("原文 <x> 不变").body)
    }

    @Test fun exactNameAndLocalOnly() {
        val tagName = thoughtName(" ＜心声.1＞ ")!!
        val raw = "<心声.1>备注</心声.1>正文<心声x1>保留</心声x1>"
        val line = Line("a","t",1,false,raw,1,summary="现有摘要")
        assertEquals(raw,line.present(null).preview)
        assertEquals(raw,line.copy(mine=true).present(ThoughtTag(tagName)).preview)
        assertEquals("正文<心声x1>保留</心声x1>",line.present(ThoughtTag(tagName)).preview)
        assertEquals("现有摘要",line.summary)
        assertEquals(raw,line.body)
        listOf("","<>","</a>","a>","1start","a b","a.*","a".repeat(33)).forEach { assertNull(thoughtName(it)) }
    }

    @Test fun splitMarkersNeverRevealContents() {
        for (raw in listOf("好<heart>花店</heart>呀","好＜heart＞花店＜/heart＞呀")) {
            for (i in 1..raw.length) {
                val visible = raw.take(i).livePreview(tag)
                assertEquals(if (i==raw.length) "好呀" else "好",visible)
            }
        }
        assertEquals("正在思考…","<heart>还在写".livePreview(tag))
        assertEquals("a < hello","a < hello".livePreview(tag))
        assertEquals("a <he",tag.parse("a <he").body)
        assertEquals("x<heart>xx","x<heart>xx".livePreview(null))
    }

    @Test fun interruptedAndNestedRemainRecoverable() {
        val unfinished = tag.parse("你好<heart>截断的内容")
        assertTrue(unfinished.unfinished)
        assertEquals("你好",unfinished.preview)
        assertEquals(listOf("截断的内容"),unfinished.notes)
        assertEquals("前后",tag.parse("前<heart>一<heart>二</heart>三</heart>后").body)
        assertTrue(tag.parse("<heart>  </heart>嗯").notes.isEmpty())
        assertEquals("</heart>没开头",tag.parse("</heart>没开头").body)
    }
}
