package app.ccr.mobile

import java.io.IOException
import java.time.*
import java.time.format.DateTimeParseException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.channels.trySendBlocking
import kotlinx.serialization.json.*
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

typealias Obj = JsonObject
val empty = Obj(emptyMap())
fun String.parse() = Json.parseToJsonElement(this).jsonObject
fun Obj.str(k: String, fallback: String = "") = (this[k] as? JsonPrimitive)?.contentOrNull ?: fallback
fun Obj.num(k: String) = str(k).toDoubleOrNull()
fun Obj.long(k: String) = str(k).toLongOrNull() ?: 0L
fun Obj.yes(k: String) = str(k) == "true"
fun Obj.obj(k: String) = this[k] as? Obj ?: empty
fun Obj.rows(k: String) = (this[k] as? JsonArray)?.filterIsInstance<Obj>().orEmpty()
fun Obj.strings(k: String) = (this[k] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }.orEmpty()
fun Obj.with(k: String, v: JsonElement) = Obj(this + (k to v))
fun Obj.text(k: String, v: String) = with(k, JsonPrimitive(v))

fun baseUrl(input: String): HttpUrl {
    val text = input.trim()
    require(text.startsWith("https://") && text.none { it.isWhitespace() || it == '\\' })
    val url = text.toHttpUrl()
    require(url.isHttps && url.username.isEmpty() && url.password.isEmpty() &&
        url.query == null && url.fragment == null && '@' !in text)
    return url.newBuilder().encodedPath(url.encodedPath.trimEnd('/') + "/v1/").build()
}

class Status(val code: Int) : IOException()
fun Throwable.readable() = when (this) {
    is Status -> when (code) {
        401 -> "凭证无效，请检查网关连接"
        403 -> "当前设备没有读取权限"
        404 -> "网关未开启这项服务，请检查地址和权限"
        409 -> "内容已变化或正在生成，请刷新后重试"
        422 -> "请检查输入内容或设置组合"
        else -> "网关返回 $code，请稍后重试"
    }
    is IOException -> "连接中断，请检查网络和网关地址"
    else -> "数据格式或设备配置异常，请检查连接"
}

data class Line(
    val id: String, val turn: String, val seq: Long, val mine: Boolean, val body: String,
    val version: Long, val summary: String = "", val time: String = "",
    val replyTo: String = "", val attachment: Obj = empty, val source: String = "",
    val quote: Obj = empty, val ask: Obj = empty, val tools: List<Obj> = emptyList()
) {
    val proactive get() = !mine && (source == "initiative:cynthia" || source == "initiative:telegram" ||
        source == "initiative:qq" || source == "initiative:wechat")
}
fun Line.day(zone: ZoneId): LocalDate? {
    if (time.isBlank()) return null
    return try { Instant.parse(time).atZone(zone).toLocalDate() }
    catch (_: DateTimeParseException) { null }
}

fun Obj.line() = Line(
    str("id"), str("turn_id"), long("seq"), str("role") == "user", str("content"),
    long("version"), str("thinking_summary"), str("created_at"), str("reply_to"), obj("attachment"), str("source"),
    obj("quote"), obj("ask"), rows("tools")
)
fun List<Line>.receipt(usage: Obj): Obj? {
    val answer = lastOrNull { !it.mine && !it.proactive } ?: return null
    return usage.takeIf { it.str("message_id") == answer.id && it.long("version") == answer.version }
}

data class Event(val kind: String, val data: Obj)
data class Partial(val attempt: String, val part: Long, val text: String)
fun Partial?.appendChunk(data: Obj): Partial? {
    val attempt = data.str("attempt_id")
    val part = data.long("part")
    if (attempt.isBlank() || part < 1) return this
    if (this == null || this.attempt != attempt) {
        return if (part == 1L) Partial(attempt, 1, data.str("text")) else this
    }
    return if (part == this.part + 1) Partial(attempt, part, text + data.str("text")) else this
}

/** Sequence numbers are immutable. Avoid sorting the entire scrollback on every update. */
fun List<Line>.mergeLine(item: Line): List<Line> {
    if (isEmpty() || last().seq < item.seq) return this + item
    val i = binarySearchBy(item.seq) { it.seq }
    if (i>=0 && this[i]==item) return this
    return toMutableList().apply { if (i>=0) set(i,item) else add(-i-1,item) }
}

class PreviewBuffer {
    private val text = StringBuilder()
    private var attempt = ""
    private var part = 0L
    fun reset() { text.clear(); attempt=""; part=0 }
    fun append(data: Obj): Boolean {
        val next = data.str("attempt_id")
        val index = data.long("part")
        if (next.isBlank()) return false
        if (attempt!=next) {
            if (index!=1L) return false
            reset()
            attempt=next
        }
        if (index!=part+1) return false
        text.append(data.str("text"))
        part=index
        return true
    }
    fun snapshot() = Partial(attempt,part,text.toString())
}

class Gateway(val address: String, private val token: String, transport: OkHttpClient = OkHttpClient()) {
    private val base = baseUrl(address)
    private val client = transport.newBuilder()
        .followRedirects(false).followSslRedirects(false)
        .connectTimeout(10, TimeUnit.SECONDS).readTimeout(35, TimeUnit.SECONDS)
        .retryOnConnectionFailure(false).build()

    init { require(token.isNotEmpty() && token.all { it.code in 33..126 }) }

    private fun request(path: String, method: String = "GET", body: Obj? = null): Request {
        val target = requireNotNull(base.resolve(path))
        require(target.scheme == base.scheme && target.host == base.host && target.port == base.port &&
            target.encodedPath.startsWith(base.encodedPath) && target.username.isEmpty() && target.password.isEmpty())
        val payload = body?.toString()?.toRequestBody("application/json".toMediaType())
        return Request.Builder().url(target).header("Authorization", "Bearer $token")
            .header("Cache-Control", "no-store").method(method, payload).build()
    }

    suspend fun call(path: String, method: String = "GET", body: Obj? = null): Obj =
        execute(request(path, method, body)) { it.string().parse() }

    suspend fun toolDetail(turn: String, id: Long): Obj {
        require(turn.matches(identifier) && id > 0)
        return call("turns/$turn/tools/$id")
    }

    suspend fun bootstrap(): Obj = try { call("bootstrap") }
        catch (e: Status) { if (e.code == 404) empty else throw e }

    suspend fun avatar(role: String, version: Long): ByteArray {
        require(role == "assistant" || role == "user")
        return execute(request("profile/$role/avatar?v=$version")) {
            readBounded(it.byteStream(), 1048576)
        }
    }

    suspend fun upload(path: String, method: String, mime: String, bytes: ByteArray): Obj {
        val req = request(path).newBuilder().method(method, bytes.toRequestBody(mime.toMediaType())).build()
        return execute(req) { it.string().parse() }
    }

    private suspend fun <T> execute(req: Request, decode: (ResponseBody) -> T): T =
        suspendCancellableCoroutine { result ->
            val task = client.newCall(req)
            task.timeout().timeout(35, TimeUnit.SECONDS)
            result.invokeOnCancellation { task.cancel() }
            task.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) = result.resumeWith(Result.failure(e))
                override fun onResponse(call: Call, response: Response) {
                    result.resumeWith(runCatching {
                        response.use {
                            if (!it.isSuccessful) throw Status(it.code)
                            decode(it.body)
                        }
                    })
                }
            })
        }

    suspend fun messages(before: Long? = null): Obj {
        val page = call("messages?limit=40" + (before?.let { "&before_seq=$it" } ?: ""))
        require(page["messages"] is JsonArray && page.str("cursor").toLongOrNull() != null)
        return page
    }

    suspend fun post(id: String, text: String, options: Obj = empty) = call("messages", "POST", buildJsonObject {
        put("client_message_id", id)
        put("content", text)
        options.forEach { (k,v) -> put(k,v) }
    })

    suspend fun cancel(turn: String, attempt: String): Obj {
        require(turn.matches(identifier) && (attempt.isEmpty() || attempt.matches(identifier)))
        val suffix = if (attempt.isEmpty()) "" else "?attempt_id=$attempt"
        return call("turns/$turn/cancel$suffix", "POST", empty)
    }

    suspend fun regenerate(line: Line, requestId: String): Obj {
        require(!line.mine && line.turn.matches(identifier))
        return call("turns/${line.turn}/regenerate", "POST", buildJsonObject {
            put("request_id", requestId)
            put("version", line.version)
        })
    }

    suspend fun select(line: Line, target: Long): Obj {
        require(!line.mine && line.turn.matches(identifier) && target in 1 until line.version)
        return call("turns/${line.turn}/select", "POST", buildJsonObject {
            put("version", line.version)
            put("target_version", target)
        })
    }

    private val identifier = Regex("[A-Za-z0-9_-]{1,128}")

    // Durable changes are reconciled against a new snapshot. Deltas never advance the cursor.
    fun events(cursor: Long): Flow<Event> = callbackFlow {
        val stream = client.newCall(request("events?after=$cursor"))
        stream.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) { close(e) }
            override fun onResponse(call: Call, response: Response) {
                try {
                    response.use {
                        if (!it.isSuccessful) throw Status(it.code)
                        val input = it.body.source()
                        var kind = ""
                        while (!call.isCanceled()) {
                            val line = input.readUtf8Line() ?: break
                            when {
                                line.startsWith("event:") -> kind = line.substringAfter(':').trim()
                                line.startsWith("data:") -> {
                                    val item = Event(kind, line.substringAfter(':').parse())
                                    if (trySendBlocking(item).isFailure) break
                                }
                            }
                        }
                    }
                    close(IOException())
                } catch (e: Exception) { close(e) }
            }
        })
        awaitClose { stream.cancel() }
    }.buffer(256)
}
