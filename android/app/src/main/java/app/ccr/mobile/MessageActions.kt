package app.ccr.mobile

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Base64
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.composables.icons.lucide.*
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

private fun compressImage(source: Bitmap): ByteArray {
    var bitmap = source
    for (size in listOf(1440, 1080, 800, 600, 400)) {
        val ratio = size.toFloat() / maxOf(bitmap.width, bitmap.height)
        if (ratio < 1f) bitmap = Bitmap.createScaledBitmap(bitmap,
            (bitmap.width*ratio).toInt().coerceAtLeast(1), (bitmap.height*ratio).toInt().coerceAtLeast(1), true)
        val out = ByteArrayOutputStream()
        check(bitmap.compress(Bitmap.CompressFormat.JPEG, 82, out))
        if (out.size() <= 131072) return out.toByteArray()
    }
    error("图片过大")
}

private fun readBounded(input: java.io.InputStream, limit: Int): ByteArray {
    val buffer = ByteArray(8192)
    val out = ByteArrayOutputStream()
    while (true) {
        val count = input.read(buffer)
        if (count < 0) break
        require(out.size()+count <= limit)
        out.write(buffer,0,count)
    }
    return out.toByteArray()
}

@Composable fun rememberPicker(s: CompanionState): (String) -> Unit {
    val resolver = LocalContext.current.contentResolver
    val scope = rememberCoroutineScope()
    fun attach(uri: Uri?, photo: Bitmap?, image: Boolean) {
        if (uri == null && photo == null) return
        val session = s.session
        scope.launch {
            s.reading = true
            try {
                val file = withContext(Dispatchers.IO) {
                    var name = "照片.jpg"
                    val bytes = if (photo != null) compressImage(photo) else {
                        requireNotNull(uri)
                        require(uri.scheme == "content")
                        val raw = requireNotNull(resolver.openInputStream(uri)).use {
                            readBounded(it,if (image) 16*1024*1024 else 24576)
                        }
                        if (image) {
                            val opts = BitmapFactory.Options().apply { inJustDecodeBounds=true }
                            BitmapFactory.decodeByteArray(raw,0,raw.size,opts)
                            require(opts.outWidth>0 && opts.outHeight>0)
                            while (maxOf(opts.outWidth,opts.outHeight)/opts.inSampleSize.coerceAtLeast(1) > 2048)
                                opts.inSampleSize = opts.inSampleSize.coerceAtLeast(1)*2
                            opts.inJustDecodeBounds=false
                            val bitmap = requireNotNull(BitmapFactory.decodeByteArray(raw,0,raw.size,opts))
                            val orientation = runCatching {
                                android.media.ExifInterface(raw.inputStream()).getAttributeInt(
                                    android.media.ExifInterface.TAG_ORIENTATION,1)
                            }.getOrDefault(1)
                            val matrix = android.graphics.Matrix()
                            when(orientation) {
                                2 -> matrix.setScale(-1f,1f)
                                3 -> matrix.setRotate(180f)
                                4 -> matrix.setScale(1f,-1f)
                                5 -> { matrix.setRotate(90f); matrix.postScale(-1f,1f) }
                                6 -> matrix.setRotate(90f)
                                7 -> { matrix.setRotate(-90f); matrix.postScale(-1f,1f) }
                                8 -> matrix.setRotate(-90f)
                            }
                            compressImage(Bitmap.createBitmap(bitmap,0,0,bitmap.width,bitmap.height,matrix,true))
                        } else {
                            require(raw.decodeToString(throwOnInvalidSequence=true).isNotBlank() && !raw.contains(0))
                            name = resolver.query(uri,arrayOf(OpenableColumns.DISPLAY_NAME),null,null,null)?.use {
                                if (it.moveToFirst()) it.getString(0) else null
                            }?.filter { it.isLetterOrDigit() || it in "._- " }?.take(90)?.ifBlank { null } ?: "文档.txt"
                            raw
                        }
                    }
                    buildJsonObject {
                        put("mime", if(image) "image/jpeg" else "text/plain")
                        put("name",name)
                        put("data",Base64.encodeToString(bytes,Base64.NO_WRAP))
                    }
                }
                if (session==s.session) s.upload=file
            } catch (e: Exception) {
                ensureActive()
                s.tell(if(image) "图片无法读取，请选择 16 MB 以内的图片" else "请选择 24 KB 以内的 UTF-8 文本")
            } finally { if (session==s.session) s.reading=false }
        }
    }
    val camera = rememberLauncherForActivityResult(ActivityResultContracts.TakePicturePreview()) { attach(null,it,true) }
    val album = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { attach(it,null,true) }
    val text = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { attach(it,null,false) }
    return { action ->
        if (!s.reading && !s.sending) try {
            when(action) {
                "拍照" -> camera.launch(null)
                "相册" -> album.launch("image/*")
                else -> text.launch(arrayOf("text/*","application/json"))
            }
        } catch (_: android.content.ActivityNotFoundException) { s.tell("没有可用的系统应用") }
    }
}

@Composable fun DraftExtras(s: CompanionState) {
    val hints = listOfNotNull(s.quote?.let { "引用  "+it.present(s.thoughtTag).preview }, s.replacement?.let { "编辑最新消息 · 发送后替换原问答" },
        s.upload?.let { "附件  "+it.str("name") }, if(s.reading) "正在读取…" else null)
    if (hints.isNotEmpty()) Row(Modifier.padding(horizontal=12.dp).fillMaxWidth()
        .background(Card,RoundedCornerShape(8.dp)).border(1.dp,Rule,RoundedCornerShape(8.dp)).padding(start=10.dp),verticalAlignment=Alignment.CenterVertically) {
        s.upload?.takeIf { it.str("mime") == "image/jpeg" }?.let {
            PhotoThumbnail(s,draft=it)
            Spacer(Modifier.width(10.dp))
        }
        Txt(hints.joinToString(" · "),14,Accent,Modifier.weight(1f),lines=2)
        if (!s.reading && !s.sending) Glyph(Lucide.X,"清除引用和附件",17) {
            if (s.replacement!=null) s.composing=""
            s.clearDraft()
        }
    }
}

@Composable fun MessageActions(s: CompanionState) {
    val line = s.selected ?: return
    var confirm by remember { mutableStateOf("") }
    val current = s.lines.lastOrNull { it.turn == line.turn }
    val latest = s.lines.lastOrNull { it.mine } == line && current == s.lines.lastOrNull()
    Txt(if (line.mine) "我的消息" else "Cynthia",18,strong=true)
    SelectionContainer { Txt(line.present(s.thoughtTag).preview,16,modifier=Modifier.padding(vertical=14.dp)) }
    if (line.attachment.str("mime") == "image/jpeg") {
        PhotoThumbnail(s,line,inSheet=true)
    } else if (line.attachment.isNotEmpty()) {
        var file by remember(line) { mutableStateOf<Obj?>(null) }
        var failed by remember(line) { mutableStateOf(false) }
        LaunchedEffect(line) {
            try { file=s.file(line) } catch (e:Exception) { ensureActive(); failed=true }
        }
        Txt(line.attachment.str("name"),14,Accent)
        file?.let {
            val bytes = remember(it) { Base64.decode(it.str("data"),Base64.DEFAULT) }
            SelectionContainer { Txt(bytes.decodeToString(),15) }
        }
        if (failed) Txt("附件读取失败",14,Muted)
    }
    if (line !in s.lines || !s.canAct) {
        Txt("消息已更新或正在生成，请稍后重新打开。",14,Muted)
        return
    }
    Entry("引用回复",icon=Lucide.MessageCircle) { s.replacement=null; s.quote=line; s.sheet=null }
    if (latest && line.attachment.isEmpty() && line.replyTo.isEmpty()) {
        Entry("编辑重发",icon=Lucide.Pencil) { confirm="编辑重发" }
    }
    Entry("删除整轮对话",icon=Lucide.Trash2) { confirm="删除" }
    if (confirm.isNotEmpty()) {
        val edit = confirm=="编辑重发"
        AlertDialog(onDismissRequest={ confirm="" },title={Text(confirm)},
            text={Text(if(edit) "发送修改后的文字会替换原问答并再次调用模型。已投递的记忆不会撤回。"
                else "这会从共享对话删除这一轮问答、附件和所有回复版本，已执行的工具和已投递的记忆不会撤回。")},
            confirmButton={ TextButton(onClick={
                if(edit) {
                    s.clearDraft()
                    s.composing=line.body
                    s.replacement=current
                    s.sheet=null
                } else s.remove(line)
                confirm=""
            }) { Text(if(edit) "开始编辑" else "确认删除") }},
            dismissButton={ TextButton(onClick={confirm=""}) { Text("取消") } })
    }
}

@Composable fun SearchMessages(s: CompanionState) {
    var query by remember { mutableStateOf("") }
    var before by remember { mutableStateOf<Long?>(null) }
    var matches by remember { mutableStateOf(listOf<Line>()) }
    var status by remember { mutableStateOf("") }
    var more by remember { mutableStateOf(false) }
    Txt("搜索聊天记录",18,strong=true)
    OutlinedTextField(query,{ query=it.take(128); before=null; matches=emptyList(); more=false },
        Modifier.fillMaxWidth().padding(vertical=12.dp),singleLine=true,placeholder={Text("输入关键词")})
    LaunchedEffect(query,before) {
        status=""
        val q=query.trim()
        if (q.isEmpty()) return@LaunchedEffect
        delay(300)
        try {
            val api=s.api
            if (api==null) matches=s.lines.asReversed().filter { q in it.body }
            else {
                val page=api.call("messages/search","POST",buildJsonObject {
                    put("q",q)
                    before?.let { put("before_seq",it) }
                })
                matches=matches+page.rows("messages").map { it.line() }
                more=page.yes("has_more")
            }
            if (matches.isEmpty()) status="没有找到相关消息"
        } catch(e:Exception) { ensureActive();status=e.readable() }
    }
    if(status.isNotEmpty()) Txt(status,14,Muted)
    matches.forEach { msg ->
        Entry(if (msg.mine) "我" else "Cynthia",hint=msg.present(s.thoughtTag).preview) {
            s.quote=msg
            s.replacement=null
            s.sheet=null
        }
    }
    if(more) TextButton(onClick={before=matches.lastOrNull()?.seq}) {Text("更早的结果")}
    if(matches.isNotEmpty()) Txt("点按结果即可引用",13,Muted)
}
