package app.ccr.mobile

import android.app.Activity
import android.content.Context
import android.content.pm.PackageManager
import android.health.connect.*
import android.health.connect.datatypes.*
import android.os.*
import android.widget.TextView
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.RequiresApi
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import java.time.*
import java.time.format.DateTimeFormatter
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.*

class HealthPrivacy : Activity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        setContentView(TextView(this).apply {
            setPadding(56,160,56,56)
            textSize=18f
            text="健康数据与隐私\n\n仅当你主动读取时，本机才向健康连接请求步数、睡眠、心率及血氧。离开页面即清除显示。没有后台读取和自动上传。\n\n点「放入输入框」只会生成草稿。发送后数据会进入共享对话，可能由网关、模型和记忆服务处理。\n\n可随时在系统健康连接设置中撤销权限。"
        })
    }
}

private val readPermissions=listOf("STEPS","SLEEP","HEART_RATE","OXYGEN_SATURATION").map {
    "android.permission.health.READ_$it"
}

data class Wellness(val steps: Long?, val sleepMinutes: Long?, val bpm: Long?, val oxygen: Double?) {
    fun details(): List<Pair<String,String>> = listOfNotNull(
        steps?.let { "今日步数" to "$it 步" },
        sleepMinutes?.let { "近 24 小时睡眠" to "${it/60} 小时 ${it%60} 分" },
        bpm?.let { "近 24 小时平均心率" to "$it 次/分" },
        oxygen?.let { "近 24 小时最新血氧" to "%.1f%%".format(it) })
}

fun Obj.wellness() = Wellness(num("steps")?.toLong(),num("sleep_minutes")?.toLong(),
    num("bpm")?.toLong(),num("oxygen"))

@RequiresApi(34)
private object DeviceHealth {
    suspend fun read(ctx: Context): Wellness {
        val manager = requireNotNull(ctx.getSystemService(HealthConnectManager::class.java))
        val now=Instant.now()
        fun period(start: Instant) = TimeInstantRangeFilter.Builder().setStartTime(start).setEndTime(now).build()
        val day=period(now.minusSeconds(86400))
        val today=period(LocalDate.now().atStartOfDay(ZoneId.systemDefault()).toInstant())
        suspend fun total(type: AggregationType<Long>, range: TimeRangeFilter): Long? =
            suspendCancellableCoroutine { cb ->
                val query = AggregateRecordsRequest.Builder<Long>(range).addAggregationType(type).build()
                manager.aggregate(query,ctx.mainExecutor,object : OutcomeReceiver<AggregateRecordsResponse<Long>,HealthConnectException> {
                    override fun onResult(result: AggregateRecordsResponse<Long>) { cb.resume(result.get(type)) }
                    override fun onError(error: HealthConnectException) { cb.resumeWithException(error) }
                })
            }
        suspend fun latestOxygen(): Double? = suspendCancellableCoroutine { cb ->
            val query = ReadRecordsRequestUsingFilters.Builder(OxygenSaturationRecord::class.java)
                .setTimeRangeFilter(day).setAscending(false).setPageSize(1).build()
            manager.readRecords(query,ctx.mainExecutor,object : OutcomeReceiver<ReadRecordsResponse<OxygenSaturationRecord>,HealthConnectException> {
                override fun onResult(result: ReadRecordsResponse<OxygenSaturationRecord>) {
                    cb.resume(result.records.firstOrNull()?.percentage?.value)
                }
                override fun onError(error: HealthConnectException) { cb.resumeWithException(error) }
            })
        }
        suspend fun <T> allowed(index: Int, query: suspend () -> T?): T? {
            if (ctx.checkSelfPermission(readPermissions[index])!=PackageManager.PERMISSION_GRANTED) return null
            return try { query() } catch (e: CancellationException) { throw e } catch (_: Exception) { null }
        }
        return Wellness(allowed(0){total(StepsRecord.STEPS_COUNT_TOTAL,today)},
            allowed(1){total(SleepSessionRecord.SLEEP_DURATION_TOTAL,day)?.div(60000)},
            allowed(2){total(HeartRateRecord.BPM_AVG,day)},allowed(3){latestOxygen()})
    }
}

@Composable fun HealthPage(s: CompanionState) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var readings by remember { mutableStateOf<Wellness?>(null) }
    var status by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val supported = Build.VERSION.SDK_INT>=34 && context.getSystemService("healthconnect") != null
    fun refresh() {
        if (Build.VERSION.SDK_INT<34 || busy) return
        busy=true
        readings=null
        scope.launch {
            try {
                val data=withTimeoutOrNull(15000) { DeviceHealth.read(context) }
                readings=data
                status=if (data==null || data.details().isEmpty()) "暂无记录，请检查权限和手环同步情况"
                    else "本机读取于 " + LocalTime.now().format(DateTimeFormatter.ofPattern("HH:mm"))
            } catch (cancel: CancellationException) { throw cancel }
            catch (_: Exception) { status="健康连接暂不可用" }
            finally { busy=false }
        }
    }
    val permission=rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { refresh() }
    Heading("健康连接")
    if (supported) {
        Button(onClick={permission.launch(readPermissions.toTypedArray())},enabled=!busy,
            modifier=Modifier.padding(vertical=12.dp)) { Text(if(busy)"读取中…" else "授权并读取") }
        Entry("刷新已授权项目") { refresh() }
        Entry("管理健康权限") {
            try { context.startActivity(android.content.Intent("android.health.connect.action.HEALTH_HOME_SETTINGS")) }
            catch (_: Exception) { status="请在系统设置中打开健康连接" }
        }
    } else Txt("需要 Android 14 及以上，并安装系统健康连接服务。",14,Accent,Modifier.padding(vertical=14.dp))
    if (s.demo) Entry("查看示例","合成数据") {
        readings=Wellness(6248,452,72,98.0)
        status="离线示例 · 非设备读数"
    }
    if (status.isNotEmpty()) Txt(status,14,Accent,Modifier.padding(vertical=12.dp))
    val fields=readings?.details().orEmpty()
    if (fields.isNotEmpty()) {
        fields.forEach { Entry(it.first,it.second) }
        var confirmShare by remember { mutableStateOf(false) }
        fun share() {
            if (s.upload!=null || s.replacement!=null || s.pending!=null || s.sending) s.tell("请先处理聊天草稿")
            else {
                s.composing=listOf(s.composing,status,fields.joinToString("，"){it.first+" "+it.second})
                    .filter { it.isNotBlank() }.joinToString("\n")
                s.go(Screen.CHAT)
            }
        }
        // The privacy consequence is confirmed once instead of standing on the page.
        Button(onClick={ if (s.pref("healthShareSeen",0)==1) share() else confirmShare=true },
            modifier=Modifier.padding(vertical=12.dp)) { Text("放入输入框") }
        if (confirmShare) AlertDialog(onDismissRequest={confirmShare=false},title={Text("健康数据会进入聊天")},
            text={Text("发送后会进入共享聊天，网关可能把它写入记忆。")},
            confirmButton={TextButton(onClick={confirmShare=false; s.save("healthShareSeen",1); share()}) {Text("继续")}},
            dismissButton={TextButton(onClick={confirmShare=false}) {Text("取消")}})
    }
    Heading("华为手环")
    val gate = s.api
    if (gate != null) Entry("读取华为运动健康","经网关") {
        if (!busy) scope.launch {
            busy=true
            readings=null
            try {
                val cloud=gate.call("life/health/huawei")
                val data=cloud.wellness()
                readings=data
                status=if (data.details().isEmpty()) "华为暂未返回可用记录"
                    else "华为运动健康 · 北京时间 " + cloud.str("as_of").take(16).replace("T"," ")
            } catch (cancel: CancellationException) { throw cancel }
            catch (e: Exception) { status=if (e is Status && e.code==404) "网关尚未配置华为授权" else "读取失败，请检查华为授权与网络" }
            finally { busy=false }
        }
    }
}
