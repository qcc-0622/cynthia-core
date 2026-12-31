package app.ccr.mobile

import android.Manifest
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.*
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean

private const val RATE = 16000

internal fun wavHeader(pcm: ByteArray, size: Int): ByteArray {
    require(size in 0..pcm.size && size % 2 == 0)
    return ByteBuffer.allocate(size + 44).order(ByteOrder.LITTLE_ENDIAN).apply {
        put("RIFF".toByteArray()).putInt(size + 36).put("WAVEfmt ".toByteArray())
        putInt(16).putShort(1).putShort(1).putInt(RATE).putInt(RATE * 2)
        putShort(2).putShort(16).put("data".toByteArray()).putInt(size).put(pcm,0,size)
    }.array()
}

@android.annotation.SuppressLint("MissingPermission") // Checked on entry and after the system prompt.
private suspend fun record(stop: AtomicBoolean): ByteArray = withContext(Dispatchers.IO) {
    val mono = AudioFormat.CHANNEL_IN_MONO
    val format = AudioFormat.ENCODING_PCM_16BIT
    val minimum = AudioRecord.getMinBufferSize(RATE,mono,format)
    require(minimum > 0)
    val audio = AudioRecord(MediaRecorder.AudioSource.MIC,RATE,mono,format,maxOf(minimum,8192))
    try {
        val data = ByteArray(60 * RATE * 2)
        var count = 0
        audio.startRecording()
        check(audio.recordingState == AudioRecord.RECORDSTATE_RECORDING)
        while (count < data.size && !stop.get()) {
            ensureActive()
            val n = audio.read(data,count,minOf(data.size-count,3200),AudioRecord.READ_NON_BLOCKING)
            check(n >= 0)
            if (n == 0) delay(15) else count += n
        }
        wavHeader(data,count)
    } finally {
        audio.release()
    }
}

/** Explicit opt-in for every cloud recording. No background capture or automatic send. */
@Composable fun DictationDialog(s: CompanionState, gate: Gateway, close: () -> Unit, system: () -> Unit) {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    val finish = remember { AtomicBoolean() }
    var task by remember { mutableStateOf<Job?>(null) }
    var uploading by remember { mutableStateOf(false) }
    fun cancel() { task?.cancel(); close() }
    fun start() {
        if (s.api !== gate || task != null || !lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) return
        task = scope.launch {
            try {
                val bytes = withTimeout(65000) { record(finish) }
                if (bytes.size < 6444) return@launch s.tell("录音太短，请再试一次")
                if (s.api !== gate) return@launch
                uploading = true
                val result = gate.upload("transcribe","POST","audio/wav",bytes)
                if (s.api === gate) {
                    val words = result.str("text").trim()
                    if (words.isBlank()) s.tell("没有听清，请再试一次") else s.composing += words
                }
            } catch (e: Exception) {
                ensureActive()
                s.tell(if (uploading) "转写未完成，未自动重试" else "录音未完成，请检查麦克风")
            } finally { if (isActive) close() }
        }
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (it) start() else s.tell("请先允许麦克风权限")
    }
    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _,event -> if (event == Lifecycle.Event.ON_STOP) cancel() }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer); task?.cancel() }
    }
    AlertDialog(onDismissRequest=::cancel,
        title={ Text(if (uploading) "正在转写…" else if (task != null) "正在录音…" else "语音输入") },
        text={ Column {
            Text("网关转写会将录音交给已配置的语音服务，可能产生费用。最长 60 秒，到时自动上传。结果只放进草稿。")
            if (task == null) TextButton(onClick={ close(); system() }) { Text("使用系统听写") }
        } },
        confirmButton={
            if (!uploading) TextButton(onClick={
                if (task != null) finish.set(true)
                else if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) start()
                else permission.launch(Manifest.permission.RECORD_AUDIO)
            }) { Text(if (task == null) "开始录音" else "完成并转写") }
        },dismissButton={ TextButton(onClick=::cancel) { Text("取消") } })
}
