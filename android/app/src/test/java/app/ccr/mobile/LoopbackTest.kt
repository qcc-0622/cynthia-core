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
    private fun loopback(port: Int) = OkHttpClient.Builder().proxy(java.net.Proxy.NO_PROXY).addInterceptor { chain ->
            val req = chain.request()
            require(req.url.host == "test.invalid")
            val dest = req.url.newBuilder().scheme("http").host("127.0.0.1").port(port).build()
            chain.proceed(req.newBuilder().url(dest).build())
        }.build()

    @Test fun modelToolAndCardRoundTrip() {
        val port = System.getenv("CCR_TOOL_LOOPBACK_PORT")?.toIntOrNull()
        org.junit.Assume.assumeNotNull(port)
        val phone = Gateway("https://test.invalid", "demo-phone", loopback(requireNotNull(port)))
        runBlocking {
            withTimeout(15000) {
                val features = phone.bootstrap().obj("features")
                assertTrue(features.yes("ask_user") && features.yes("tool_details"))
                val cursor = phone.messages().long("cursor")
                val turn = phone.post("question","杭州天气怎么样？").str("turn_id")
                var tools = listOf<Obj>()
                var ask = empty
                phone.events(cursor).first { event ->
                    when (event.kind) {
                        "tool.started","tool.finished" -> tools = tools.upsertTool(event.data)
                        "ask" -> ask = event.data
                    }
                    event.kind == "turn.completed"
                }
                assertEquals(listOf("查天气","提问"),tools.map { it.str("label") })
                assertTrue(tools.all { it.str("status") == "succeeded" })
                val snapshot = phone.messages()
                val reply = snapshot.rows("messages").last().line()
                assertEquals(ask.str("ask_id"),snapshot.obj("open_ask").str("ask_id"))
                assertEquals("带哪把伞？",reply.ask.str("question"))
                val weather = phone.toolDetail(turn,reply.tools.first().long("tool_id"))
                assertEquals("杭州",weather.obj("args").str("city"))
                assertEquals("模拟预报原文：有雨",weather.str("result"))
                phone.post("answer",ask.choiceText(1),empty.with("ask_answer",ask.answerPayload(1)))
                phone.events(snapshot.long("cursor")).first { it.kind == "turn.completed" }
                val closed = phone.messages()
                assertTrue(closed.obj("open_ask").isEmpty())
                assertEquals(1L,closed.rows("messages").first { it.str("id")==reply.id }.line().ask.long("choice"))
            }
        }
    }

    @Test fun crossChannelExchange() {
        val port = System.getenv("CCR_LOOPBACK_PORT")?.toIntOrNull()
        org.junit.Assume.assumeNotNull(port)
        requireNotNull(port)
        val local = loopback(port)
        val phone = Gateway("https://test.invalid", "demo-phone", local)
        val other = Gateway("https://test.invalid", "demo-other", local)
        runBlocking {
            withTimeout(15000) {
                val boot = phone.bootstrap()
                assertTrue(boot.obj("features").yes("quote_v2"))
                assertTrue(boot.obj("features").yes("transcribe"))
                val wav = wavHeader(ByteArray(32000),32000)
                val result = phone.upload("transcribe","POST","audio/wav",wav)
                assertEquals("只存草稿", result.str("text"))
                assertEquals(1000L,result.long("duration_ms"))
                val profile = phone.call("profile","PUT",buildJsonObject {
                    put("revision",boot.obj("profile").long("revision"))
                    put("assistant",empty.text("name","月"))
                })
                assertEquals("月", profile.obj("assistant").str("name"))
                assertEquals(profile,other.messages().obj("profile"))
                val letter = phone.messages().rows("messages").single().line()
                assertTrue(letter.proactive)
                assertEquals(letter,other.messages().rows("messages").single().line())
                val alert = phone.call("life/alerts").obj("latest")
                val live = phone.call("life/alerts?after=0&wait=1")
                assertTrue(live.yes("wait_supported"))
                assertEquals(alert,live.obj("latest"))
                assertEquals(letter.id,alert.str("id"))
                assertEquals(letter.seq,alert.long("seq"))
                assertEquals(setOf("id","seq"),alert.keys)
                try {
                    other.call("life/alerts")
                    fail("The other channel must not read private alerts")
                } catch (e: Status) { assertEquals(403,e.code) }
                phone.call("turns/${letter.turn}?version=${letter.version}", "DELETE")
                val cursor = phone.messages().long("cursor")
                val demo = other.post("tagged","标签测试")
                var partial: Partial? = null
                val tag = ThoughtTag("heart")
                phone.events(cursor).first { event ->
                    if (event.kind == "text.delta") {
                        partial = partial.appendChunk(event.data)
                        val visible = partial!!.text.livePreview(tag)
                        assertFalse("窗边" in visible || "<" in visible)
                    }
                    event.kind == "turn.completed"
                }
                assertNotNull(partial)
                val modelReply = phone.messages().rows("messages").last().line()
                assertEquals(listOf("窗边的花"),modelReply.present(tag).notes)
                assertEquals(listOf("花开了"),modelReply.present(ThoughtTag("心声")).notes)
                assertEquals(modelReply,other.messages().rows("messages").last().line())
                assertEquals(demo.str("turn_id"),modelReply.turn)
                phone.call("turns/${modelReply.turn}?version=${modelReply.version}", "DELETE")
                val start = phone.messages()
                assertTrue(start.rows("messages").isEmpty())
                assertTrue(phone.call("life/alerts").obj("latest").isEmpty())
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
                val controls=phone.call("controls")
                assertEquals(0L,controls.long("revision"))
                val change=buildJsonObject {
                    put("revision",0)
                    put("settings",controls.obj("settings").with("enabled", JsonPrimitive(true)))
                }
                assertTrue(phone.call("controls","PUT",change).obj("settings").yes("enabled"))
                try {
                    other.call("controls/cache")
                    fail("Other channel must not read cache history")
                } catch(e:Status) { assertEquals(403,e.code) }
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
                val firstVersion = final.rows("messages").last().line()
                val regenerate = phone.regenerate(firstVersion, "retry-1")
                assertEquals(regenerate, phone.regenerate(firstVersion,"retry-1"))
                phone.events(final.long("cursor")).first { it.kind == "turn.completed" }
                val changed = other.messages()
                val second = changed.rows("messages").last().line()
                assertEquals(2L,second.version)
                val path = "turns/${second.turn}/answers"
                assertEquals(2,other.call(path).rows("answers").size)
                assertEquals(3L,phone.select(second, 1).long("version"))
                val restored = other.messages().rows("messages").last().line()
                assertEquals(firstVersion.body,restored.body)
                assertEquals(3L,restored.version)
                try {
                    other.select(second, 1)
                    fail("Selecting on stale version must fail")
                } catch (e: Status) { assertEquals(409,e.code) }
                val active = phone.regenerate(restored,"retry-2")
                try {
                    phone.cancel(restored.turn,regenerate.str("attempt_id"))
                    fail("Old attempt must not cancel current retry")
                } catch (e: Status) { assertEquals(409,e.code) }
                val stopped = phone.cancel(restored.turn, active.str("attempt_id"))
                assertEquals("cancelled",stopped.str("regeneration"))
                assertEquals(restored,other.messages().rows("messages").last().line())
                val newTurn = phone.post("phone-2","停止测试").str("turn_id")
                assertEquals("cancelled",phone.cancel(newTurn, "").str("state"))
                assertTrue(other.messages().rows("messages").last().line().mine)
                val file = buildJsonObject {
                    put("name","test.txt")
                    put("mime","text/plain")
                    put("data","SGVsbG8=")
                }
                val upload = phone.post("attachment","文件测试",buildJsonObject {
                    put("attachment",file)
                    put("reply_to",restored.id)
                    put("quote",requireNotNull(restored.quoteRef(null,"面试")).payload())
                })
                val shared = other.messages().rows("messages").last { it.str("id")==upload.str("message_id") }.line()
                assertEquals(restored.id,shared.replyTo)
                assertEquals("面试",shared.quote.str("text"))
                assertEquals("test.txt",shared.attachment.str("name"))
                assertFalse(shared.attachment.containsKey("data"))
                assertEquals("SGVsbG8=",other.call("turns/${shared.turn}/attachment").str("data"))
                val found = phone.call("messages/search","POST",buildJsonObject { put("q","文件测试") })
                assertEquals(shared,found.rows("messages").single().line())
            }
        }
    }
}
