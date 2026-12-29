package app.ccr.mobile

import kotlinx.coroutines.flow.*
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.*
import okhttp3.OkHttpClient
import org.junit.Assert.*
import org.junit.Test

/** Enabled only by the disposable FastAPI test runner. No cleartext switch in the app. */
class LoopbackTest {
    @Test fun crossChannelExchange() {
        val port = System.getenv("CCR_LOOPBACK_PORT")?.toIntOrNull()
        org.junit.Assume.assumeNotNull(port)
        requireNotNull(port)
        val local = OkHttpClient.Builder().proxy(java.net.Proxy.NO_PROXY).addInterceptor { chain ->
            val req = chain.request()
            require(req.url.host == "test.invalid")
            val dest = req.url.newBuilder().scheme("http").host("127.0.0.1").port(port).build()
            chain.proceed(req.newBuilder().url(dest).build())
        }.build()
        val phone = Gateway("https://test.invalid", "demo-phone", local)
        val other = Gateway("https://test.invalid", "demo-other", local)
        runBlocking {
            withTimeout(15000) {
                val start = phone.messages()
                assertTrue(start.rows("messages").isEmpty())
                val cfg = phone.call("life/settings")
                val payload = buildJsonObject {
                    put("revision",cfg.long("revision"))
                    put("settings",cfg.obj("settings").with("mood_enabled",JsonPrimitive(true)))
                }
                assertTrue(phone.call("life/settings", "PUT", payload).obj("settings").yes("mood_enabled"))
                try {
                    other.call("life/settings")
                    fail("Other channel must not read private settings")
                } catch (e: Status) { assertEquals(403, e.code) }
                val first = phone.post("phone-1","下午有面试")
                assertEquals(first.str("turn_id"),phone.post("phone-1","下午有面试").str("turn_id"))
                var part: Partial? = null
                phone.events(start.long("cursor")).first {
                    if (it.kind == "text.delta") part = part.appendChunk(it.data)
                    it.kind == "turn.completed"
                }
                val history = other.messages()
                assertEquals(2,history.rows("messages").size)
                assertTrue(part?.text?.isNotBlank() == true)
                assertTrue(history.rows("messages").last().line().body.startsWith(part!!.text))
                other.post("other-1","结束啦")
                phone.events(history.long("cursor")).first { it.kind == "turn.completed" }
                val final = phone.messages()
                assertEquals(4,final.rows("messages").size)
                assertTrue(final.rows("messages").last().line().body.contains("面试"))
                assertEquals(other.messages(),final)
                assertTrue(phone.call("life/mood").obj("current").isNotEmpty())
                assertTrue(phone.call("life/initiative").yes("dry_run"))
                assertTrue(phone.call("usage/latest").obj("latest").isEmpty())
                assertEquals(2, phone.messages(final.rows("messages")[2].line().seq).rows("messages").size)
            }
        }
    }
}
