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
    BUDGET("后台预算"), HEALTH("健康与睡眠"), STYLE("外观与字体"), TOOLS("工具管理"), MEMORY("长期记忆"), CONNECT("网关连接")
}
val lifeTabs = listOf(Screen.TODAY, Screen.JOURNAL, Screen.LOG, Screen.PLANS)
enum class Sheet { MOOD, USAGE, REPLIES, ACTIONS, SEARCH, VOICE }
data class Pending(val id: String, val body: String, val options: Obj)
class CompanionState(app: Application) : AndroidViewModel(app) {
    private val vault = Vault(app)
    private val prefs = app.getSharedPreferences("look", Context.MODE_PRIVATE)
    fun pref(key: String, default: Int) = prefs.getInt(key, default)
    fun save(key: String, value: Int) { prefs.edit().putInt(key, value).apply() }
    var tagName by mutableStateOf(thoughtName(prefs.getString("tagName",null).orEmpty()) ?: "heart")
        private set
    var thoughtTag by mutableStateOf(if (prefs.getBoolean("foldTag",true)) ThoughtTag(tagName) else null)
        private set
    fun configureTag(enabled: Boolean, name: String) {
        tagName = requireNotNull(thoughtName(name))
        thoughtTag = if (enabled) ThoughtTag(tagName) else null
        prefs.edit().putString("tagName",tagName).putBoolean("foldTag",enabled).apply()
    }
    var size by mutableIntStateOf(pref("size", 17))
    var tint by mutableIntStateOf(pref("tint", 1))
    var radius by mutableIntStateOf(pref("radius", 8))
    var compact by mutableStateOf(pref("compact", 1) == 1)
    var avatars by mutableIntStateOf(pref("avatars", 32))
    var displayUsage by mutableStateOf(pref("usage", 1) == 1)
    var serif by mutableStateOf(pref("serif", 0) == 1)
    var painting by mutableStateOf(pref("painting", 0) == 1)
    var glass by mutableStateOf(pref("glass", 0) == 1)
    var low by mutableIntStateOf(pref("low", 30000))
    var high by mutableIntStateOf(pref("high", 34000))
    val notices = MutableSharedFlow<String>(extraBufferCapacity = 8)
    fun tell(message: String) { notices.tryEmit(message) }

    private val stack = mutableStateListOf(Screen.CHAT)
    val page get() = stack.last()
    val rootPage get() = stack.last { it == Screen.CHAT || it in lifeTabs || it == Screen.SETTINGS }
    val depth get() = stack.lastIndex - stack.indexOf(rootPage)
    var sheet by mutableStateOf<Sheet?>(null)
    var plus by mutableStateOf(false)
    var returning by mutableStateOf(false)
        private set
    fun go(next: Screen) {
        plus = false
        sheet = null
        if (next == page) return
        returning = false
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
            stack.size > 1 -> { returning = true; stack.removeAt(stack.lastIndex) }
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
    var selected by mutableStateOf<Line?>(null)
    private var quoted by mutableStateOf<Line?>(null)
    /** The message being replied to. Setting it directly quotes the whole message. */
    var quote: Line?
        get() = quoted
        set(value) { quoted = value; quotePart = null }
    val profile get() = data("profile")
    val assistantName get() = profile.obj("assistant").str("name", "Cynthia")
    val userName get() = profile.obj("user").str("name", "我")
    val features get() = data("bootstrap").obj("features")
    var openAsk by mutableStateOf(empty)
        private set
    var liveTools by mutableStateOf(listOf<Obj>())
        private set

    var foldedAskId by mutableStateOf("")
    val showingQuestion get() = page == Screen.CHAT && sheet == null &&
        openAsk.isNotEmpty() && openAsk.str("ask_id") != foldedAskId

    fun respond(card: Obj, index: Int? = null, custom: String = "") {
        if (card.isEmpty() || openAsk.str("ask_id") != card.str("ask_id")) return
        if (index != null && index !in card.strings("options").indices) return
        val text = index?.let { card.choiceText(it) } ?: custom.trim()
        if (text.isNotBlank()) submitMessage(text, index)
    }

    private fun updateCard(card: Obj) {
        val id = card.str("ask_id")
        if (id.isBlank()) return
        if (card.str("state") == "open") openAsk = card
        else if (openAsk.str("ask_id") == id) openAsk = empty
        lines = lines.map { if (it.ask.str("ask_id") == id) it.copy(ask = card) else it }
    }

    fun demoTools() {
        if (!demo || !canAct) return
        if (openAsk.isNotEmpty()) return demoQuestion()
        go(Screen.CHAT)
        val turn = UUID.randomUUID().toString()
        val seq = (lines.lastOrNull()?.seq ?: 0L) + 1
        lines += Line(turn,turn,seq,true,"明天在杭州有什么安排？出门要带伞吗？",1)
        sending = true
        demoJob = scope.launch {
            try {
                suspend fun step(id: Long, name: String, label: String, ms: Long, args: Obj, result: String) {
                    val row = buildJsonObject {
                        put("tool_id",id)
                        put("name",name)
                        put("label",label)
                        put("status","started")
                    }
                    liveTools = liveTools.upsertTool(row)
                    delay(ms)
                    liveTools = liveTools.upsertTool(row.text("status","succeeded")
                        .with("duration_ms",JsonPrimitive(ms))
                        .with("demo_detail",empty.with("args",args).text("result",result)))
                }
                step(1,"mcp.weather.forecast","查天气",780,empty.text("city","杭州"),"杭州，午后有小雨，气温 22–26 ℃。")
                step(2,"mcp.calendar.list","看日程",1020,empty.text("day","2026-06-15"),"15:00 · 看展")
                lines += Line("a$turn",turn,seq+1,false,"明天下午三点去看展。杭州午后有小雨，记得带把伞。",1,
                    tools=liveTools)
            } finally {
                liveTools = emptyList()
                sending = false
            }
        }
    }

    fun demoQuestion() {
        if (!demo || !canAct) return
        foldedAskId = ""
        if (openAsk.isNotEmpty()) return go(Screen.CHAT)
        val id = UUID.randomUUID().toString().replace("-", "")
        val card = buildJsonObject {
            put("ask_id", id)
            put("message_id", id)
            put("state", "open")
            put("question", "周末想去哪儿走走？")
            put("options", JsonArray(listOf("海边","山里","留在家里","先去花市挑一束洋桔梗，等傍晚凉快一点，再沿着河边慢慢走回家").map { JsonPrimitive(it) }))
        }
        val args = empty.text("question",card.str("question")).with("options",card.getValue("options"))
        val tool = empty.text("label","提问").text("status","succeeded").text("name","core.ask_user")
            .with("tool_id",JsonPrimitive(1)).with("demo_detail",empty.with("args",args).text("result","已生成提问卡片"))
        lines += Line(id,id,(lines.lastOrNull()?.seq ?: 0L)+1,false,card.str("question"),1,
            ask=card,tools=listOf(tool))
        openAsk = card
        go(Screen.CHAT)
    }

    fun dismissAsk() {
        if (demo) return updateCard(openAsk.text("state","dismissed"))
        val gate = api ?: return
        val id = openAsk.str("ask_id")
        if (!canAct || !id.matches(Regex("[a-f0-9]{32}"))) return
        editing = true
        scope.launch {
            try {
                gate.call("asks/$id/dismiss", "POST", empty)
                if (openAsk.str("ask_id") == id) updateCard(openAsk.text("state", "dismissed"))
            } catch (e: Exception) {
                ensureActive()
                tell(e.readable())
                reconnect++
            } finally { if (isActive) editing = false }
        }
    }

    var quotePart by mutableStateOf<QuoteRef?>(null)
        private set
    fun quoteSelection(line: Line, ref: QuoteRef) {
        replacement = null
        quote = line
        if (ref.text.codePointCount(0,ref.text.length) > 4096 ||
            line.body.substring(ref.start,ref.end) != ref.text) {
            quote = null
            return tell("请选择一段连续正文，最多 4096 字，不能跨过心声")
        }
        if (!demo && !features.yes("quote_v2")) return tell("当前网关仅支持整条引用")
        quotePart = ref
    }
    var replacement by mutableStateOf<Line?>(null)
    var upload by mutableStateOf<Obj?>(null)
    var reading by mutableStateOf(false)
    private val demoFiles = mutableMapOf<String,Obj>()
    var sending by mutableStateOf(false)
    var workingTurn by mutableStateOf("")
    var workingAttempt by mutableStateOf("")
    var editing by mutableStateOf(false)
    var stopping by mutableStateOf(false)
    private var retryAnswer: Pair<Line,String>? = null
    val canAct get() = !editing && !sending && workingTurn.isEmpty() && !stopping
    var answerTarget by mutableStateOf<Line?>(null)
    private var demoReplies by mutableStateOf(listOf<String>())
    private var demoJob: Job? = null
    private var moodPoll: Job? = null
    val busy get() = workingTurn.isNotEmpty() || (demo && sending)
    val retrying get() = retryAnswer?.first == answerTarget
    val versions: List<Obj> get() {
        val line = answerTarget ?: return emptyList()
        if (demo) return demoReplies.mapIndexed { i, text ->
            buildJsonObject { put("version", i+1); put("content", text) }
        }
        val answers = data("turns/${line.turn}/answers")
        return if (answers.long("version") == line.version) answers.rows("answers") else emptyList()
    }
    var article by mutableStateOf("")
    val content = mutableStateMapOf<String, Obj>()
    val errors = mutableStateMapOf<String, String>()
    val fetching = mutableStateMapOf<String, Boolean>()
    fun data(path: String) = content[path] ?: empty
    val mood get() = data("life/mood").obj("current")
    val latest get() = lines.receipt(data("usage/latest").obj("latest"))
    val settings get() = data("life/settings").obj("settings")
    val outreach get() = settings.obj("outreach")
    var controlling by mutableStateOf(false)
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
        openAsk = empty
        liveTools = emptyList()
        content.clear()
        errors.clear()
        fetching.clear()
        lines = emptyList()
        if (next == null) {
            sample.forEach { (path, obj) -> if (obj is Obj) content[path] = obj }
            var turn = ""
            lines = sample.rows("messages").mapIndexed { i, obj ->
                val msg = obj.line()
                if (msg.mine) turn = msg.id
                msg.copy(turn=turn, seq=(i+1).toLong(), version=1)
            }
        }
        article = ""
        composing = ""
        sync = ""
        workingTurn = ""
        workingAttempt = ""
        editing = false
        stopping = false
        retryAnswer = null
        answerTarget = null
        demoReplies = emptyList()
        demoJob = null
        moodPoll = null
        more = false
        partial = null
        pending = null
        selected = null
        quote = null
        replacement = null
        upload = null
        reading = false
        demoFiles.clear()
        loadingOlder = false
        controlling = false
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
                if (requestIds[path] == index && (path != "profile" || value.long("revision") >= profile.long("revision")))
                    content[path] = value
            } catch (e: Exception) {
                ensureActive()
                if (requestIds[path] == index) {
                    errors[path] = e.readable()
                    if (path != "profile") content.remove(path)
                }
            } finally {
                if (isActive && requestIds[path] == index) fetching[path] = false
            }
        }
    }

    fun loadUsage() { load("usage/latest", "?low=$low&high=$high") }
    fun loadPage() {
        if (page == Screen.MEMORY && !demo) content.remove("controls/recall")
        val paths = when (page) {
            Screen.TODAY -> listOf("diary", "life/mood", "life/checks", "life/initiative")
            Screen.JOURNAL -> listOf("diary")
            Screen.DIARY -> listOf(article)
            Screen.LOG -> listOf("life/checks")
            Screen.PLANS, Screen.CONTACT -> listOf("life/initiative", "life/checks")
            Screen.CACHE -> listOf("usage/daily","controls/cache")
            Screen.SETTINGS -> listOf("usage/daily")
            Screen.BUDGET -> listOf("controls")
            Screen.MOOD, Screen.WAKE, Screen.CHANNELS, Screen.MODELS ->
                listOf("life/mood", "life/models", "life/channels", "life/settings")
            Screen.MEMORY -> listOf("memory","memory/review","controls/recall") + latestActivity()
            Screen.TOOLS -> listOf("controls","controls/tools") + latestActivity()
            else -> emptyList()
        }
        paths.forEach { load(it) }
    }

    fun latestActivity() = lines.lastOrNull { !it.mine && !it.proactive }?.let { listOf("turns/${it.turn}/activity") }.orEmpty()

    fun control(path: String, body: Obj, done: () -> Unit = {}) {
        if (controlling) return
        val gate = api
        if (gate==null) {
            if (path=="controls") {
                val old=data(path)
                content[path]=old.with("settings",body.obj("settings")).with("revision",JsonPrimitive(old.long("revision")+1))
            } else if(path=="memory") content[path]=data(path).with("paused",body.getValue("paused"))
            done()
            tell("已更新本次演示")
            return
        }
        controlling=true
        scope.launch {
            try {
                val post = path.endsWith("/approval") || path.endsWith("/skip")
                val reply=gate.call(path,if(post) "POST" else "PUT",body)
                ensureActive()
                if (!post) {
                    requestIds[path] = requestIds.getOrDefault(path,0)+1
                    fetching[path]=false
                    content[path]=reply
                }
                if (path=="memory" && body.yes("paused")) content.remove("controls/recall")
                done()
                loadPage()
                tell(if(path.endsWith("/skip") && !reply.yes("withdrawn")) "已开始投递，无法撤回" else "网关已确认")
            } catch(e:Exception) {
                ensureActive()
                tell(e.readable())
                loadPage()
            } finally { if(isActive) controlling=false }
        }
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
                invalidateInitiative()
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

    fun openReplies() {
        val line = lines.lastOrNull()?.takeIf { !it.mine }
        answerTarget = line
        sheet = Sheet.REPLIES
        if (line == null || line.proactive) return
        if (demo) {
            if (demoReplies.isEmpty()) demoReplies = listOf(line.body)
        } else load("turns/${line.turn}/answers")
    }

    fun regenerate(line: Line) {
        if (demo && demoReplies.isEmpty() && line == lines.lastOrNull()) demoReplies = listOf(line.body)
        answer(line)
    }

    fun answer(line: Line, target: Long? = null) {
        if (!canAct) return
        sheet = null
        if (line != lines.lastOrNull()) return tell("最新回复已变化，请重新查看")
        val gate = api
        if (gate == null) {
            val text = if (target == null) {
                if (line.version % 2L == 1L) "明早见。记得看看新开的那朵花。" else "那就把这束花留在窗边吧。"
            } else demoReplies.getOrNull(target.toInt() - 1) ?: return
            demoReplies = demoReplies + text
            if (openAsk.str("message_id") == line.id) openAsk = empty
            lines = lines.dropLast(1) + line.copy(body = text, version = line.version+1, summary = "", ask=empty, tools=emptyList())
            return
        }
        editing = true
        scope.launch {
            try {
                if (target == null) {
                    val id = retryAnswer?.takeIf { it.first == line }?.second ?: UUID.randomUUID().toString()
                    retryAnswer = line to id
                    gate.regenerate(line, id)
                } else gate.select(line, target)
                retryAnswer = null
                invalidateInitiative()
                reconnect++
            } catch (e: Exception) {
                ensureActive()
                if (e is Status && e.code in 400..499) retryAnswer = null
                tell(e.readable())
                reconnect++
            } finally { if (isActive) editing = false }
        }
    }

    fun stopReply() {
        if (!busy || stopping) return
        val gate = api
        if (gate == null) {
            demoJob?.cancel()
            sending = false
            pending = null
            return
        }
        val turn = workingTurn
        val attempt = workingAttempt
        stopping = true
        scope.launch {
            try {
                val result = gate.cancel(turn, attempt)
                if (result.str("state") == "cancelled" || result.str("regeneration") == "cancelled")
                    tell("已停止回复")
                else tell("这轮回复已结束")
            } catch (e: Exception) {
                ensureActive()
                tell(e.readable())
            } finally {
                if (isActive) { stopping = false; reconnect++ }
            }
        }
    }

    private fun invalidateInitiative() {
        val path = "life/initiative"
        requestIds[path] = requestIds.getOrDefault(path, 0) + 1
        fetching[path] = false
        content.remove(path)
    }

    fun actions(line: Line) {
        selected = line
        sheet = Sheet.ACTIONS
    }

    fun clearDraft() {
        upload = null
        quote = null
        replacement = null
    }

    fun remove(line: Line) {
        if (!canAct || line !in lines) return
        sheet = null
        val gate = api
        val current = lines.lastOrNull { it.turn == line.turn } ?: return
        if (gate == null) {
            if (current == lines.lastOrNull()) demoReplies = emptyList()
            lines = lines.filterNot { it.turn == line.turn }
            if (openAsk.str("message_id") == line.id) openAsk = empty
            demoFiles.remove(line.turn)
            return
        }
        editing = true
        scope.launch {
            try {
                gate.call("turns/${line.turn}?version=${current.version}", "DELETE")
                lines = lines.filterNot { it.turn == line.turn }
                invalidateInitiative()
                refreshCompanion()
            } catch (e: Exception) {
                ensureActive()
                tell(e.readable())
                reconnect++
            } finally { if (isActive) editing=false }
        }
    }

    suspend fun file(line: Line) = api?.call("turns/${line.turn}/attachment") ?: demoFiles.getValue(line.turn)

    fun send(accepted: (String) -> Unit = {}) = submitMessage(accepted=accepted)

    private fun submitMessage(answerText: String? = null, choice: Int? = null, accepted: (String) -> Unit = {}) {
        if (reading) return
        val fromCard = answerText != null
        val text = answerText ?: composing.trim().ifEmpty { if (upload != null) "请看看这份附件。" else "" }
        if (!canAct || text.isEmpty()) return
        if (text.length > 16384) return tell("每条消息最多 16384 个字符")
        val edit = replacement.takeUnless { fromCard }
        val file = upload.takeUnless { fromCard }
        val ref = quote.takeUnless { fromCard }
        val options = buildJsonObject {
            if (file != null) put("attachment", file)
            if (ref != null) put("reply_to",ref.id)
            if (!fromCard) quotePart?.let { put("quote",it.payload()) }
            if (fromCard) put("ask_answer",openAsk.answerPayload(choice))
            else if (edit == null && openAsk.isNotEmpty()) put("ask_answer",openAsk.answerPayload(text))
            if (edit != null) put("replace",buildJsonObject {
                put("turn_id",edit.turn)
                put("version",edit.version)
            })
        }
        // A lost HTTP response may be followed by an SSE event closing the card.
        // Retry with the original client ID even if that event changed openAsk.
        val entry = pending?.takeIf {
            it.body == text && (it.options == options || (openAsk.isEmpty() && "ask_answer" in it.options &&
                it.options - "ask_answer" == options - "ask_answer"))
        }
            ?: Pending(UUID.randomUUID().toString(), text, options)
        fun outgoing(id: String, turn: String, seq: Long) = Line(id, turn, seq, true, text, 1,
            replyTo=ref?.id.orEmpty(), quote=options.obj("quote"), attachment=file?.let { Obj(it - "data") } ?: empty)
        val original = composing
        pending = entry
        sending = true
        val gate = api
        val job = scope.launch {
            try {
                if (gate == null) {
                    if (openAsk.isNotEmpty()) {
                        val answer = options.obj("ask_answer")
                        updateCard(if (answer.isEmpty()) openAsk.text("state","void")
                            else openAsk.text("state","answered").with("choice", answer.getValue("choice")))
                    }
                    demoReplies = emptyList()
                    if (!fromCard) {
                        composing = ""
                        clearDraft()
                    }
                    if (edit != null) {
                        lines = lines.filterNot { it.turn == edit.turn }
                        demoFiles.remove(edit.turn)
                    }
                    if (file != null) demoFiles[entry.id] = file
                    lines = lines + outgoing(entry.id, entry.id, (lines.lastOrNull()?.seq ?: 0)+1)
                    accepted(entry.id)
                    delay(550)
                    val reply = when {
                        "花" in text -> "那就放在窗边吧，早上的光正好。"
                        "晚安" in text -> "晚安，明早见。"
                        else -> "收到啦。这是离线体验，连接网关就能和我继续聊了。"
                    }
                    lines = lines + Line("a" + entry.id, entry.id, lines.last().seq+1, false, reply, 1, "这条回复来自本机演示。")
                } else {
                    val receipt = gate.post(entry.id, text, entry.options)
                    val sentAnswer = entry.options.obj("ask_answer")
                    if (sentAnswer.isNotEmpty() && openAsk.str("ask_id") == sentAnswer.str("ask_id")) {
                        updateCard(openAsk.text("state","answered").with("choice",sentAnswer.getValue("choice")))
                    }
                    accepted(receipt.str("turn_id"))
                    if (!fromCard) {
                        if (composing == original) composing = ""
                        clearDraft()
                    }
                    if (edit != null) lines = lines.filterNot { it.turn == edit.turn }
                    val turn = receipt.str("turn_id")
                    if (lines.none { it.turn == turn && !it.mine } && workingTurn.isBlank()) {
                        workingTurn = turn
                        workingAttempt = ""
                    }
                    if (lines.none { it.id == receipt.str("message_id") }) {
                        lines = lines.mergeLine(outgoing(receipt.str("message_id"), turn, receipt.long("seq"))
                            .copy(quote=receipt.obj("quote")))
                    }
                    // Keep the current stream and earlier pages when the POST succeeds.
                    if (workingTurn == turn) {
                        runCatching { gate.call("turns/$turn") }.getOrNull()?.let { state ->
                            if (workingTurn == turn && state.str("state") !in listOf("queued", "running")) {
                                reconnect++
                            }
                        }
                    }
                }
                pending = null
            } catch (e: Exception) {
                ensureActive()
                if (e is Status && e.code in listOf(404,409,422) && ("ask_answer" in options || "quote" in options)) {
                    pending = null
                    reconnect++
                    tell("提问或引用可能已变化，草稿已保留，请确认后再发")
                } else tell(e.readable() + "，保留原文再次发送可重试")
            } finally { if (isActive) sending = false }
        }
        if (gate == null) demoJob = job
    }

    private fun refreshCompanion() {
        if (page in listOf(Screen.MEMORY,Screen.CACHE,Screen.TOOLS)) loadPage()
        loadUsage()
        load("life/mood")
        moodPoll?.cancel()
        moodPoll = scope.launch {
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
                val boot = gate.bootstrap()
                content["bootstrap"] = boot
                val page = gate.messages()
                currentCoroutineContext().ensureActive()
                val profile = (page["profile"] as? Obj) ?: boot.obj("profile")
                if (profile.long("revision") >= this.profile.long("revision")) content["profile"] = profile
                openAsk = page.obj("open_ask")
                liveTools = emptyList()
                lines = page.rows("messages").map { it.line() }
                more = page.yes("has_more")
                partial = null
                sync = ""
                val last = lines.lastOrNull()?.turn
                val state = if (last != null) gate.call("turns/$last") else empty
                val active = state.str("state") in listOf("queued", "running")
                workingTurn = if (active) last.orEmpty() else ""
                workingAttempt = if (active) state.str("attempt_id") else ""
                if (state.str("state") == "running" && features.yes("tool_activity")) {
                    liveTools = withTimeoutOrNull(1800) {
                        try { gate.call("turns/$last/activity").runningTools(workingAttempt) }
                        catch (_: java.io.IOException) { emptyList() }
                    }.orEmpty()
                }
                if (!active && lines.lastOrNull()?.mine == true && state.str("state") in listOf("failed","interrupted"))
                    tell("上次回复未完成")
                if (retryAnswer?.first != lines.lastOrNull()) retryAnswer = null
                refreshCompanion()
                val stream=PreviewBuffer()
                var render: Job? = null
                try {
                    gate.events(page.long("cursor")).collect { event ->
                        backoff = 1000
                        val d = event.data
                        if (event.kind.startsWith("turn.") || event.kind.startsWith("regeneration.") ||
                            (event.kind=="message.created" && d.str("role")=="assistant" && !d.line().proactive)) {
                            render?.cancel()
                            stream.reset()
                        }
                        when (event.kind) {
                            "profile.updated" -> load("profile")
                            "ask", "ask.updated" -> updateCard(d)
                            "tool.started", "tool.finished" -> {
                                if (workingTurn == d.str("turn_id") && workingAttempt == d.str("attempt_id"))
                                    liveTools = liveTools.upsertTool(d)
                                lines = lines.map { line ->
                                    if (line.turn == d.str("turn_id") && line.tools.any { it.long("tool_id") == d.long("tool_id") })
                                        line.copy(tools=line.tools.upsertTool(d)) else line
                                }
                            }
                            "text.delta" -> {
                                if (stream.append(d) && render?.isActive != true) {
                                    render = scope.launch {
                                        delay(32)
                                        partial = stream.snapshot()
                                    }
                                }
                                workingTurn = d.str("turn_id")
                                workingAttempt = d.str("attempt_id")
                            }
                            "turn.started", "regeneration.queued" -> {
                                liveTools = emptyList()
                                partial = null
                                workingTurn = d.str("turn_id")
                                workingAttempt = d.str("attempt_id")
                            }
                            "message.created", "message.updated" -> {
                                val msg = d.line()
                                lines = lines.mergeLine(msg)
                                if (!msg.mine && !msg.proactive) {
                                    partial = null
                                    liveTools = emptyList()
                                }
                                invalidateInitiative()
                                if (msg.proactive || event.kind == "message.updated") refreshCompanion()
                            }
                            "message.deleted" -> {
                                val deleted = d.str("id")
                                if (quote?.id == deleted) quote=null
                                if (selected?.id == deleted) { selected=null; if(sheet==Sheet.ACTIONS) sheet=null }
                                if (openAsk.str("message_id") == deleted) openAsk = empty
                                lines = lines.filterNot { it.id == deleted }.map {
                                    if (it.quote.str("source_message_id") == deleted)
                                        it.copy(quote=it.quote.with("source_deleted",JsonPrimitive(true))) else it
                                }
                                invalidateInitiative()
                                refreshCompanion()
                            }
                            else -> if (event.kind.startsWith("turn.") || event.kind.startsWith("regeneration.")) {
                                if (workingTurn == d.str("turn_id")) {
                                    liveTools = emptyList()
                                    workingTurn = ""
                                    workingAttempt = ""
                                    partial = null
                                }
                                if (event.kind.endsWith("failed") || event.kind.endsWith("interrupted"))
                                    tell("这次回复未完成")
                                refreshCompanion()
                            }
                        }
                    }
                } finally { render?.cancel() }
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
