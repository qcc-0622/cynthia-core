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
        if (!Alerts.allowed(ctx)) return s.tell("请先在系统设置中允许 CCR 通知")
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
        else "仅提醒发给 CCR 的新来信，隐藏正文。约每 15 分钟检查一次，省电模式下可能延迟。",13,Muted)
}
