package app.ccr.mobile

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.*
import android.speech.*
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.*
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.composables.icons.lucide.*
import kotlinx.coroutines.delay
import java.util.Locale

private fun speechIntent() = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
    .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
    .putExtra(RecognizerIntent.EXTRA_LANGUAGE,"zh-CN")
    .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE,true)
    .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS,1)

@Composable fun rememberDictation(s: CompanionState): () -> Unit {
    var session by remember { mutableIntStateOf(-1) }
    val input = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val text = result.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()?.trim()
        if (result.resultCode == android.app.Activity.RESULT_OK && session == s.session && !text.isNullOrBlank()) {
            s.composing += text
        }
        session = -1
    }
    return {
        session = s.session
        try { input.launch(speechIntent()) }
        catch (_: Exception) { s.tell("系统未提供语音输入，可使用键盘听写") }
    }
}

fun Line.spoken(tag: ThoughtTag?) = if (mine || proactive) "" else present(tag).body.trim()

/** Voice sessions never capture a background conversation or read a different channel's reply. */
@Composable fun VoiceSheet(s: CompanionState) {
    val ctx = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val main = remember { Handler(Looper.getMainLooper()) }
    var status by remember { mutableStateOf("准备好就开始吧") }
    var words by remember { mutableStateOf("") }
    var answer by remember { mutableStateOf("") }
    var turn by remember { mutableStateOf("") }
    var active by remember { mutableStateOf(false) }
    var epoch by remember { mutableIntStateOf(0) }
    var mic by remember { mutableStateOf<SpeechRecognizer?>(null) }
    var tts by remember { mutableStateOf<TextToSpeech?>(null) }
    fun stop(reason: String) {
        epoch++
        active=false
        turn=""
        mic?.cancel()
        mic?.destroy()
        mic=null
        tts?.stop()
        tts?.shutdown()
        tts=null
        status=reason
    }
    fun listen() {
        if (!active || !lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return stop("已暂停")
        val id = ++epoch
        status="正在听…"
        try {
            mic?.destroy()
            val device = if (Build.VERSION.SDK_INT >= 31 && SpeechRecognizer.isOnDeviceRecognitionAvailable(ctx))
                SpeechRecognizer.createOnDeviceSpeechRecognizer(ctx) else SpeechRecognizer.createSpeechRecognizer(ctx)
            mic=device
            device.setRecognitionListener(object : RecognitionListener {
                override fun onReadyForSpeech(b: Bundle?) {}
                override fun onBeginningOfSpeech() {}
                override fun onRmsChanged(level: Float) {}
                override fun onBufferReceived(data: ByteArray?) {}
                override fun onPartialResults(b: Bundle?) {}
                override fun onEvent(event: Int, b: Bundle?) {}
                override fun onEndOfSpeech() { if (id == epoch) status="正在识别…" }
                override fun onError(error: Int) {
                    if (id == epoch) stop(if (error == SpeechRecognizer.ERROR_NO_MATCH ||
                        error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) "没听清，点一下再说" else "语音识别不可用，请检查权限及语音服务")
                }
                override fun onResults(b: Bundle?) {
                    if (id != epoch || !active) return
                    val text = b?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.trim()
                    if (text.isNullOrBlank()) return stop("没听清，点一下再说")
                    if (!s.canAct || s.composing.isNotEmpty() || s.reading || s.sheet != Sheet.VOICE ||
                        !lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return stop("已暂停，请先查看聊天")
                    val request = ++epoch
                    words=text
                    answer=""
                    status="等他回应…"
                    s.composing=text
                    turn="pending"
                    s.send { accepted -> if (epoch == request) turn=accepted }
                }
            })
            device.startListening(speechIntent())
        } catch (_: Exception) { stop("系统语音服务不可用") }
    }
    fun start() {
        if (s.composing.isNotEmpty() || s.quote!=null || s.upload!=null || s.replacement!=null || s.pending!=null)
            return stop("请先处理输入框里的草稿")
        if (!s.canAct || s.reading) return stop("请等这一轮结束")
        if (!(Build.VERSION.SDK_INT >= 31 && SpeechRecognizer.isOnDeviceRecognitionAvailable(ctx)) &&
            !SpeechRecognizer.isRecognitionAvailable(ctx)) return stop("设备没有可用的语音识别服务")
        val id=++epoch
        active=true
        status="准备语音服务…"
        tts=TextToSpeech(ctx.applicationContext) { code ->
            main.post {
                if (id != epoch || !active) return@post
                val engine=tts
                if (engine == null || code != TextToSpeech.SUCCESS || engine.setLanguage(Locale.SIMPLIFIED_CHINESE) < 0) {
                    stop("请先安装中文朗读语音")
                    return@post
                }
                engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(key: String?) {}
                    override fun onDone(key: String?) { main.post { if (key==epoch.toString() && active) listen() } }
                    @Deprecated("Android compatibility")
                    override fun onError(key: String?) { main.post { if (key==epoch.toString()) stop("朗读失败") } }
                })
                listen()
            }
        }
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (it && s.sheet == Sheet.VOICE) start() else stop("请允许麦克风权限")
    }
    DisposableEffect(lifecycle) {
        val observer=LifecycleEventObserver { _,event ->
            if (event==Lifecycle.Event.ON_STOP) stop("已暂停")
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer); stop("已结束"); main.removeCallbacksAndMessages(null) }
    }
    val reply = if (turn.isBlank()) null else s.lines.lastOrNull { it.turn==turn && !it.mine && !it.proactive }
    LaunchedEffect(turn,reply,s.sending) {
        if (!active || turn.isBlank()) return@LaunchedEffect
        if (reply == null) {
            if (turn=="pending" && !s.sending) stop("发送未完成，文字已留在输入框")
            else { delay(75000); stop("等待超时，请回到聊天查看") }
        } else {
            turn=""
            answer=reply.spoken(s.thoughtTag)
            status="正在朗读…"
            val max=TextToSpeech.getMaxSpeechInputLength()
            if (answer.isBlank()) stop("本轮没有可朗读的正文")
            else if (answer.length > max) stop("回复较长，请回到聊天阅读")
            else if (tts?.speak(answer,TextToSpeech.QUEUE_FLUSH,null,epoch.toString()) != TextToSpeech.SUCCESS)
                stop("无法朗读，请检查系统语音设置")
        }
    }
    Column(Modifier.fillMaxWidth().padding(vertical=16.dp),horizontalAlignment=Alignment.CenterHorizontally) {
        Art(0, Modifier.size(94.dp))
        Txt("Cynthia",21,modifier=Modifier.padding(top=12.dp))
        Txt(status,15,Accent,Modifier.padding(vertical=12.dp))
        if (words.isNotEmpty()) Txt(words,15,Muted,lines=3)
        if (answer.isNotEmpty()) Txt(answer,17,modifier=Modifier.padding(vertical=10.dp),lines=6)
        Txt("开始后，识别到的文字会自动发送到当前对话。朗读结束后继续听。系统语音服务可能联网。",13,Muted,Modifier.padding(vertical=12.dp))
        if (s.demo) Txt("离线演示 · 使用本机示例回复",13,Muted)
        Row(verticalAlignment=Alignment.CenterVertically) {
            Button(onClick={
                if (active) stop("已暂停")
                else if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO)==PackageManager.PERMISSION_GRANTED) start()
                else permission.launch(Manifest.permission.RECORD_AUDIO)
            }) { Text(if(active) "暂停" else "开始对话") }
            Glyph(Lucide.PhoneOff,"结束通话",color=Accent) { stop("已结束"); s.sheet=null }
        }
    }
}
