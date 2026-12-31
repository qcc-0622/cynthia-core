package app.ccr.mobile

import android.Manifest
import android.app.*
import android.app.job.*
import android.content.*
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import java.util.UUID
import kotlinx.coroutines.*

/** Only a sequence watermark and an opt-in generation live alongside the device binding. */
object Alerts {
    @Volatile var chatVisible = false
    fun cursor(ctx: Context) = prefs(ctx).getLong("seen",0)
    const val OPEN = "app.ccr.mobile.OPEN_CHAT"
    private const val ID = 502
    private const val CHANNEL = "contact"
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("device", Context.MODE_PRIVATE)
    fun generation(ctx: Context) = prefs(ctx).getString("alerts", null)
    fun allowed(ctx: Context): Boolean {
        val manager = ctx.getSystemService(NotificationManager::class.java)
        return manager.areNotificationsEnabled() &&
            manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE
    }
    @Synchronized fun enable(ctx: Context, baseline: Long) {
        val manager = ctx.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,"主动来信",NotificationManager.IMPORTANCE_DEFAULT))
        check(allowed(ctx))
        val job = JobInfo.Builder(ID, ComponentName(ctx, AlertJob::class.java))
            .setPeriodic(15 * 60_000L).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setPersisted(true).build()
        check(ctx.getSystemService(JobScheduler::class.java).schedule(job) == JobScheduler.RESULT_SUCCESS)
        prefs(ctx).edit().putString("alerts",UUID.randomUUID().toString()).putLong("seen",baseline).apply()
    }
    @Synchronized fun disable(ctx: Context) {
        ctx.stopService(Intent(ctx,LiveAlerts::class.java))
        prefs(ctx).edit().remove("alerts").remove("seen").apply()
        ctx.getSystemService(JobScheduler::class.java).cancel(ID)
        ctx.getSystemService(NotificationManager::class.java).cancel(ID)
    }
    @Synchronized fun seen(ctx: Context, seq: Long) {
        if (generation(ctx) == null || seq < prefs(ctx).getLong("seen",0)) return
        prefs(ctx).edit().putLong("seen",seq).apply()
        ctx.getSystemService(NotificationManager::class.java).cancel(ID)
    }
    @Synchronized fun post(ctx: Context, expected: String, seq: Long): Boolean {
        if (expected != generation(ctx) || seq <= prefs(ctx).getLong("seen",0) || !allowed(ctx)) return false
        if (chatVisible) return false
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return false
        val intent = Intent(ctx,MainActivity::class.java).setAction(OPEN)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val tap = PendingIntent.getActivity(ctx,ID,intent,PendingIntent.FLAG_IMMUTABLE)
        val notice = Notification.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.cameo_mark).setContentTitle("Cynthia").setContentText("有新的主动来信")
            .setVisibility(Notification.VISIBILITY_PRIVATE).setContentIntent(tap).setAutoCancel(true).build()
        ctx.getSystemService(NotificationManager::class.java).notify(ID,notice)
        prefs(ctx).edit().putLong("seen",seq).apply()
        return true
    }
}

private suspend fun Gateway.latestAlert() = call("life/alerts").obj("latest").long("seq")

class AlertJob : JobService() {
    private var task: Job? = null
    override fun onStartJob(params: JobParameters): Boolean {
        val key = Alerts.generation(this) ?: return false
        if (!Alerts.allowed(this)) return false
        task = CoroutineScope(Dispatchers.Main).launch {
            try {
                val gate = withContext(Dispatchers.IO) { Vault(applicationContext).read() }
                if (gate != null) Alerts.post(applicationContext,key,gate.latestAlert())
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                // Offline or revoked binding. Leave the cursor intact for the next scheduled run.
            } finally {
                if (isActive) jobFinished(params,false)
            }
        }
        return true
    }
    override fun onStopJob(params: JobParameters): Boolean {
        task?.cancel()
        return false
    }
}

@Composable fun NotificationSettings(s: CompanionState) {
    val ctx = LocalContext.current
    val gate = s.api
    if (gate == null) {
        Entry("模拟工具调用","仅本机") { s.demoTools() }
        Entry("模拟提问卡片","仅本机") { s.demoQuestion() }
        Entry("模拟主动来信","仅本机") {
            if (s.busy) s.tell("等这轮回复结束再试")
            else {
                val id = UUID.randomUUID().toString()
                s.lines += Line(id,id,(s.lines.lastOrNull()?.seq ?: 0L)+1,false,
                    "刚看了天气，今晚山上会降温。去观星的话，记得带件外套。",1,source="initiative:cynthia")
                s.go(Screen.CHAT)
            }
        }
        return
    }
    var enabled by remember(gate) { mutableStateOf(Alerts.generation(ctx) != null) }
    var loading by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    fun start() {
        if (s.api !== gate || loading) return
        if (!Alerts.allowed(ctx)) return s.tell("请先在系统设置中允许 Lune 通知")
        loading = true
        scope.launch {
            try {
                val seq = gate.latestAlert()
                if (s.api === gate && !s.connecting) {
                    Alerts.enable(ctx,seq)
                    enabled = true
                }
            } catch (cancel: CancellationException) { throw cancel }
            catch (e: Exception) { s.tell(e.readable()) }
            finally { loading = false }
        }
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (it) start() else s.tell("通知权限未开启")
    }
    Toggle("本机主动来信提醒",enabled,!loading) {
        if (!it) { Alerts.disable(ctx); enabled = false }
        else if (Build.VERSION.SDK_INT >= 33) permission.launch(Manifest.permission.POST_NOTIFICATIONS)
        else start()
    }
    Txt(if (enabled && !Alerts.allowed(ctx)) "系统已关闭通知，请在系统设置中恢复。"
        else "仅提醒发给 Lune 的主动来信，隐藏正文。默认约每 15 分钟检查一次，省电时可能延迟。",13,Muted)
    if (enabled) {
        Toggle("实时接收",LiveAlerts.running) { start ->
            val intent=Intent(ctx,LiveAlerts::class.java)
            if (start) {
                try { ctx.startForegroundService(intent) }
                catch (_: Exception) { s.tell("无法启动，请允许后台运行") }
            } else ctx.stopService(intent)
        }
        Txt("开启后保留常驻通知，可能增加耗电。重启或系统停止服务后回到定时检查。",13,Muted)
    }
}

/** Explicit foreground messaging session. The wait endpoint never returns conversation text. */
class LiveAlerts : Service() {
    companion object {
        var running by mutableStateOf(false)
            private set
    }
    private var job: Job? = null
    override fun onBind(intent: Intent?) = null
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val channel="live"
        val manager=getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(channel,"实时接收",NotificationManager.IMPORTANCE_LOW))
        val stop=PendingIntent.getService(this,0,Intent(this,LiveAlerts::class.java).setAction("stop"),PendingIntent.FLAG_IMMUTABLE)
        val notice=Notification.Builder(this,channel).setSmallIcon(R.drawable.cameo_mark)
            .setOngoing(true).setContentTitle("正在接收主动来信").setOnlyAlertOnce(true)
            .addAction(Notification.Action.Builder(null,"停止实时接收",stop).build()).build()
        startForeground(503,notice)
        val key=Alerts.generation(this)
        if (intent?.action=="stop" || key==null || !Alerts.allowed(this)) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (job?.isActive == true) return START_NOT_STICKY
        running=true
        job=CoroutineScope(Dispatchers.Main).launch {
            try {
                val gate=withContext(Dispatchers.IO) { Vault(applicationContext).read() } ?: return@launch
                var retry=1500L
                while (isActive && Alerts.generation(applicationContext)==key && Alerts.allowed(applicationContext)) {
                    if (Alerts.chatVisible) { delay(1500); continue }
                    try {
                        val cursor=Alerts.cursor(applicationContext)
                        val result=gate.call("life/alerts?after=$cursor&wait=18")
                        if (!result.yes("wait_supported")) break
                        val seq=result.obj("latest").long("seq")
                        if (seq>cursor) Alerts.post(applicationContext,key,seq)
                        retry=1500L
                        delay(300)
                    } catch (e: Exception) {
                        ensureActive()
                        if (e is Status && e.code in listOf(401,403,404,422)) break
                        delay(retry)
                        retry=(retry*2).coerceAtMost(60000)
                    }
                }
            } catch (cancel: CancellationException) { throw cancel }
            catch (_: Exception) { /* credential unavailable, periodic job remains */ }
            finally { if (isActive) stopSelf() }
        }
        return START_NOT_STICKY
    }
    override fun onDestroy() {
        job?.cancel()
        running=false
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }
}
