package app.ccr.mobile

import org.junit.Assert.*
import org.junit.Test

class DeviceTest {
    @Test fun spokenReplyExcludesBothNotes() {
        val reply = Line("a","t",3,false,"<heart>私语</heart>早安",1,summary="摘要")
        val tag = ThoughtTag("heart")
        assertEquals("早安",reply.spoken(tag))
        for (channel in listOf("qq","wechat","telegram","cynthia")) {
            assertEquals("",reply.copy(source="initiative:"+channel).spoken(tag))
        }
        assertEquals("",reply.copy(mine=true).spoken(tag))
    }
    @Test fun deviceAndCloudReadingsStayOptional() {
        assertTrue(empty.wellness().details().isEmpty())
        val data = """{"steps":0,"sleep_minutes":481,"bpm":70}""".parse().wellness()
        assertEquals(3,data.details().size)
        assertEquals("8 小时 1 分",data.details()[1].second)
    }
    @Test fun longStreamAndHistory() {
        val buffer=PreviewBuffer()
        repeat(10000) { i ->
            val item=empty.text("attempt_id","one").text("part",(i+1).toString()).text("text","花")
            assertTrue(buffer.append(item))
            assertFalse(buffer.append(item))
        }
        assertEquals(10000,buffer.snapshot().text.length)
        assertTrue(buffer.append(empty.text("attempt_id","two").text("part","1").text("text","新")))
        assertEquals("新",buffer.snapshot().text)
        val lines=List(20000){ Line("m$it","t",it.toLong(),false,"hi",1) }
        val updated=lines[100].copy(body="改答",version=2)
        val changed=lines.mergeLine(updated)
        assertEquals(20000,changed.size)
        assertSame(changed,changed.mergeLine(updated))
        assertEquals(updated,changed[100])
        assertEquals(20001,changed.mergeLine(updated.copy(id="late",seq=20000)).size)
    }
}
