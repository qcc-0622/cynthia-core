package app.ccr.mobile

import kotlinx.coroutines.runBlocking
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test

class GatewayTest {
    @Test fun secureRoot() {
        assertEquals("https://test.invalid/api/companion/v1/", baseUrl("https://test.invalid/api/companion/").toString())
        listOf("http://test.invalid", "https://a:b@test.invalid", "https://test.invalid/?x",
            "https://test.invalid/#reply","https://test.invalid\\evil").forEach {
            assertThrows(IllegalArgumentException::class.java) { baseUrl(it) }
        }
    }
    @Test fun lastReplyOnly() {
        val sample = """{"message_id":"a","version":1}""".parse()
        val answer = Line("a", "t", 1, false, "Hi", 1)
        assertEquals(sample, listOf(answer, answer.copy(mine = true)).receipt(sample))
        assertNull(listOf(answer.copy(version = 2)).receipt(sample))
        assertNull(listOf(answer, answer.copy(id = "next")).receipt(sample))
    }
    @Test fun localDayBoundaries() {
        val zone = java.time.ZoneId.of("Asia/Shanghai")
        val line = Line("a", "t", 1, false, "Hi", 1, time = "2026-12-30T15:59:59.999Z")
        assertEquals(30, line.day(zone)?.dayOfMonth)
        assertEquals(31, line.copy(time = "2026-12-30T16:00:00Z").day(zone)?.dayOfMonth)
        assertNull(line.copy(time = "invalid").day(zone))
        assertNull(line.copy(time = "").day(zone))
    }
    @Test fun repeatedChunk() {
        val first = """{"attempt_id":"a","part":1,"text":"花"}""".parse()
        val start = (null as Partial?).appendChunk(first)
        assertEquals("花", start.appendChunk(first)?.text)
        assertEquals("花开", start.appendChunk("""{"attempt_id":"a","part":2,"text":"开"}""".parse())?.text)
    }
    @Test fun postContainsNoClientHistory() = runBlocking {
        val http = OkHttpClient.Builder().addInterceptor {
            val request = it.request()
            assertEquals("https://test.invalid/api/companion/v1/messages", request.url.toString())
            assertEquals("Bearer demo", request.header("Authorization"))
            val body = okio.Buffer().also { b -> request.body!!.writeTo(b) }.readUtf8().parse()
            assertEquals(setOf("client_message_id", "content"), body.keys)
            assertEquals("昨晚", body.str("content"))
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(202).message("OK")
                .body("""{"turn_id":"t7"}""".toResponseBody()).build()
        }.build()
        val gate = Gateway("https://test.invalid/api/companion", "demo", http)
        assertEquals("t7", gate.post("test", "昨晚").str("turn_id"))
    }
}
