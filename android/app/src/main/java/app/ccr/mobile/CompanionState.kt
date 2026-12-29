package app.ccr.mobile

import android.app.Application
import android.content.Context
import androidx.compose.runtime.*
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import java.util.UUID
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import kotlinx.serialization.json.*

enum class Screen(val label: String) {
    CHAT("Cynthia"), TODAY("生活"), JOURNAL("生活"), LOG("生活"), PLANS("生活"),
    SETTINGS("设置"), DIARY("日记"), CACHE("缓存监控"), MOOD("心情详情"),
    CONTACT("主动联系记录"), CHANNELS("联系渠道"), WAKE("主动与唤醒"), MODELS("模型设置"),
    STYLE("外观与字体"), TOOLS("工具管理"), MEMORY("长期记忆"), CONNECT("网关连接")
}
val lifeTabs = listOf(Screen.TODAY, Screen.JOURNAL, Screen.LOG, Screen.PLANS)
enum class Sheet { MOOD, USAGE }
data class Pending(val id: String, val body: String)
class CompanionState(app: Application) : AndroidViewModel(app) {
    private val vault = Vault(app)
    private val prefs = app.getSharedPreferences("look", Context.MODE_PRIVATE)
    fun pref(key: String, default: Int) = prefs.getInt(key, default)
    fun save(key: String, value: Int) { prefs.edit().putInt(key, value).apply() }
    var size by mutableIntStateOf(pref("size", 17))
    var tint by mutableIntStateOf(pref("tint", 1))
    var radius by mutableIntStateOf(pref("radius", 8))
    var compact by mutableStateOf(pref("compact", 1) == 1)
    var avatars by mutableIntStateOf(pref("avatars", 32))
    var displayUsage by mutableStateOf(pref("usage", 1) == 1)
    var serif by mutableStateOf(pref("serif", 1) == 1)
    var low by mutableIntStateOf(pref("low", 30000))
    var high by mutableIntStateOf(pref("high", 34000))
    val notices = MutableSharedFlow<String>(extraBufferCapacity = 8)
    fun tell(message: String) { notices.tryEmit(message) }

    private val stack = mutableStateListOf(Screen.CHAT)
    val page get() = stack.last()
    var sheet by mutableStateOf<Sheet?>(null)
    var plus by mutableStateOf(false)
    fun go(next: Screen) {
        plus = false
        sheet = null
        if (next == page) return
        if (next == Screen.CHAT || next in lifeTabs || next == Screen.SETTINGS) {
            stack.clear()
            stack.add(Screen.CHAT)
        }
        if (next != Screen.CHAT) stack.add(next)
    }
    fun back() {
        when {
            sheet != null -> sheet = null
            plus -> plus = false
            stack.size > 1 -> stack.removeAt(stack.lastIndex)
        }
    }

    var ready by mutableStateOf(false)
    var api by mutableStateOf<Gateway?>(null)
        private set
    val demo get() = api == null
    var session by mutableIntStateOf(0)
    var reconnect by mutableIntStateOf(0)
    var connecting by mutableStateOf(false)
    var sync by mutableStateOf("")
    var lines by mutableStateOf(listOf<Line>())
    var more by mutableStateOf(false)
    var loadingOlder by mutableStateOf(false)
    var partial by mutableStateOf<Partial?>(null)
    var composing by mutableStateOf("")
    var pending by mutableStateOf<Pending?>(null)
    var sending by mutableStateOf(false)
    var workingTurn by mutableStateOf("")
    var article by mutableStateOf("")
    val content = mutableStateMapOf<String, Obj>()
    val errors = mutableStateMapOf<String, String>()
    val fetching = mutableStateMapOf<String, Boolean>()
    fun data(path: String) = content[path] ?: empty
    val mood get() = data("life/mood").obj("current")
    val latest get() = lines.receipt(data("usage/latest").obj("latest"))
    val settings get() = data("life/settings").obj("settings")
    val outreach get() = settings.obj("outreach")
    var saving by mutableStateOf(false)
    private var tasks = SupervisorJob(viewModelScope.coroutineContext.job)
    private val scope get() = CoroutineScope(tasks + Dispatchers.Main.immediate)
    private val sample by lazy { app.assets.open("demo.json").bufferedReader().use { it.readText().parse() } }

    init {
        viewModelScope.launch {
            try { switch(withContext(Dispatchers.IO) { vault.read() }) }
            catch (_: Exception) {
                switch(null)
                go(Screen.CONNECT)
                sync = "无法打开本机凭证，请重新配对"
            }
        }
    }

    private fun switch(next: Gateway?) {
        tasks.cancel()
        tasks = SupervisorJob(viewModelScope.coroutineContext.job)
        reconnect = 0
        ready = true
        session++
        api = next
        content.clear()
        errors.clear()
        fetching.clear()
        lines = emptyList()
        if (next == null) {
            sample.forEach { (path, obj) -> if (obj is Obj) content[path] = obj }
            lines = sample.rows("messages").map { it.line() }
        }
        article = ""
        composing = ""
        sync = ""
        workingTurn = ""
        more = false
        partial = null
        pending = null
        loadingOlder = false
        saving = false
        sending = false
        go(Screen.CHAT)
        stack.clear()
        stack.add(Screen.CHAT)
    }

    fun connect(address: String, token: String, remember: Boolean, done: (String) -> Unit) {
        if (connecting || sending) return
        connecting = true
        viewModelScope.launch {
            try {
                val gate = Gateway(address.trim().trimEnd('/'), token.trim())
                gate.messages()
                if (remember) {
                    withContext(Dispatchers.IO) { vault.save(gate.address, token.trim()) }
                    switch(gate)
                    tell("设备已连接")
                } else done("测试通过 · 可以读取对话")
            } catch (t: Exception) {
                done(if (t is IllegalArgumentException) "请填写 HTTPS 根地址和设备凭证" else t.readable())
            } finally { connecting = false }
        }
    }

    fun disconnect() {
        if (connecting) return
        connecting = true
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) { vault.clear() }
                switch(null)
                tell("本机凭证已清除，回到离线演示")
            } catch (_: Exception) { tell("凭证清除失败") }
            finally { connecting = false }
        }
    }

    private val requestIds = mutableMapOf<String, Int>()
    fun load(path: String, query: String = "") {
        val gate = api ?: return
        val index = requestIds.getOrDefault(path, 0) + 1
        requestIds[path] = index
        fetching[path] = true
        errors.remove(path)
        scope.launch {
            try {
                val value = gate.call(path + query)
                ensureActive()
                if (requestIds[path] == index) content[path] = value
            } catch (e: Exception) {
                ensureActive()
                if (requestIds[path] == index) {
                    errors[path] = e.readable()
                    content.remove(path)
                }
            } finally {
                if (isActive && requestIds[path] == index) fetching[path] = false
            }
        }
    }

    fun loadUsage() { load("usage/latest", "?low=$low&high=$high") }
    fun loadPage() {
        val paths = when (page) {
            Screen.TODAY -> listOf("diary", "life/mood", "life/checks", "life/initiative")
            Screen.JOURNAL -> listOf("diary")
            Screen.DIARY -> listOf(article)
            Screen.LOG -> listOf("life/checks")
            Screen.PLANS, Screen.CONTACT -> listOf("life/initiative", "life/checks")
            Screen.CACHE, Screen.SETTINGS -> listOf("usage/daily")
            Screen.MOOD, Screen.WAKE, Screen.CHANNELS, Screen.MODELS ->
                listOf("life/mood", "life/models", "life/channels", "life/settings")
            Screen.MEMORY -> listOf("memory")
            Screen.TOOLS -> lines.lastOrNull { !it.mine }?.let { listOf("turns/${it.turn}/activity") }.orEmpty()
            else -> emptyList()
        }
        paths.forEach { load(it) }
    }

    fun change(newSettings: Obj) {
        if (saving || settings.isEmpty()) return
        val old = data("life/settings")
        val gate = api
        if (gate == null) {
            content["life/settings"] = old.with("settings", newSettings)
            return
        }
        saving = true
        scope.launch {
            try {
                val body = buildJsonObject {
                    put("revision", old.long("revision"))
                    put("settings", newSettings)
                }
                val result = gate.call("life/settings", "PUT", body)
                ensureActive()
                requestIds["life/settings"] = requestIds.getOrDefault("life/settings", 0) + 1
                fetching["life/settings"] = false
                content["life/settings"] = result
                load("life/mood")
                content.remove("life/initiative")
                tell("网关设置已更新")
            } catch (e: Exception) {
                ensureActive()
                tell(e.readable())
                load("life/settings")
            } finally { if (isActive) saving = false }
        }
    }

    fun cancelPlan(id: Long) {
        val gate = api
        if (gate == null) {
            val page = data("life/initiative")
            content["life/initiative"] = page.with("plans", JsonArray(page.rows("plans").map {
                if (it.long("id") == id) it.text("state", "cancelled") else it
            }))
            return
        }
        scope.launch {
            try {
                val result = gate.call("life/plans/$id", "DELETE")
                tell(if (result.yes("cancelled")) "计划已取消" else "计划已结束")
                load("life/initiative")
            } catch (e: Exception) { ensureActive(); tell(e.readable()) }
        }
    }

    fun moreDiary() {
        val gate = api ?: return
        val before = data("diary")
        val rows = before.rows("entries")
        scope.launch {
            try {
                val page = gate.call("diary?offset=" + rows.size)
                if (data("diary") === before) content["diary"] = page.with("entries",
                    JsonArray((rows + page.rows("entries")).distinctBy { it.long("id") }))
            } catch (e: Exception) { ensureActive(); tell(e.readable()) }
        }
    }

    fun older() {
        val gate = api ?: return
        if (loadingOlder || !more) return
        val before = lines.firstOrNull()?.seq ?: return
        loadingOlder = true
        scope.launch {
            try {
                val page = gate.messages(before)
                if (before == lines.firstOrNull()?.seq) {
                    lines = page.rows("messages").map { it.line() } + lines
                    more = page.yes("has_more")
                }
            } catch (e: Exception) { ensureActive(); tell(e.readable()) }
            finally { if (isActive) loadingOlder = false }
        }
    }

    fun send() {
        val text = composing.trim()
        if (sending || text.isEmpty() || workingTurn.isNotEmpty()) return
        if (text.length > 16384) return tell("每条消息最多 16384 个字符")
        val entry = pending?.takeIf { it.body == text } ?: Pending(UUID.randomUUID().toString(), text)
        pending = entry
        sending = true
        val gate = api
        scope.launch {
            try {
                if (gate == null) {
                    composing = ""
                    lines = lines + Line(entry.id, "", 0, true, text, 1)
                    delay(550)
                    val reply = when {
                        "花" in text -> "那就放在窗边吧，早上的光正好。"
                        "晚安" in text -> "晚安，明早见。"
                        else -> "收到啦。这是离线体验，连接网关就能和我继续聊了。"
                    }
                    lines = lines + Line("a" + entry.id, "", 0, false, reply, 1, "这条回复来自本机演示。")
                } else {
                    val receipt = gate.post(entry.id, text)
                    if (composing.trim() == text) composing = ""
                    val turn = receipt.str("turn_id")
                    if (lines.none { it.turn == turn && !it.mine }) workingTurn = turn
                    if (lines.none { it.id == receipt.str("message_id") }) {
                        lines = lines + Line(receipt.str("message_id"), turn, receipt.long("seq"), true, text, 1)
                    }
                    // Replaying an idempotent submission can return an already-ended turn.
                    if (workingTurn.isNotEmpty()) reconnect++
                }
                pending = null
            } catch (e: Exception) {
                ensureActive()
                tell(e.readable() + "，保留原文再次发送可重试")
            } finally { if (isActive) sending = false }
        }
    }

    private fun refreshCompanion() {
        loadUsage()
        load("life/mood")
        scope.launch {
            repeat(5) {
                delay(1800)
                if (data("life/mood").obj("latest").str("status") !in listOf("queued", "running")) return@launch
                load("life/mood")
            }
        }
    }

    suspend fun watch() {
        val gate = api ?: return
        var backoff = 1000L
        while (currentCoroutineContext().isActive) {
            try {
                val page = gate.messages()
                lines = page.rows("messages").map { it.line() }
                more = page.yes("has_more")
                partial = null
                sync = ""
                val last = lines.lastOrNull()?.takeIf { it.mine }?.turn
                workingTurn = if (last != null && gate.call("turns/$last").str("state") in listOf("queued", "running")) last else ""
                refreshCompanion()
                gate.events(page.long("cursor")).collect { event ->
                    backoff = 1000
                    val d = event.data
                    when (event.kind) {
                        "text.delta" -> partial = partial.appendChunk(d)
                        "turn.started" -> { partial = null; workingTurn = d.str("turn_id") }
                        "message.created", "message.updated" -> {
                            val msg = d.line()
                            lines = (lines.filterNot { it.id == msg.id } + msg).sortedBy { it.seq }
                            if (!msg.mine) partial = null
                            content.remove("life/initiative")
                        }
                        "message.deleted" -> {
                            lines = lines.filterNot { it.id == d.str("id") }
                            refreshCompanion()
                        }
                        else -> if (event.kind.startsWith("turn.")) {
                            partial = null
                            if (workingTurn == d.str("turn_id")) workingTurn = ""
                            if (event.kind != "turn.completed") tell("这次回复未完成")
                            refreshCompanion()
                        }
                    }
                }
            } catch (e: Exception) {
                currentCoroutineContext().ensureActive()
                sync = e.readable()
                if (e is Status && e.code in listOf(401, 403, 404)) return
                delay(backoff)
                backoff = (backoff * 2).coerceAtMost(30000L)
            }
        }
    }
}
