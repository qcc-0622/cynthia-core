package app.ccr.mobile

import android.graphics.BitmapFactory
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

val LocalAvatars = compositionLocalOf<Map<Int,ImageBitmap>> { emptyMap() }

@Composable fun rememberAvatars(s: CompanionState): Map<Int,ImageBitmap> {
    val gate = s.api ?: return emptyMap()
    val images = remember(gate) { mutableStateMapOf<Int,ImageBitmap>() }
    listOf("assistant","user").forEachIndexed { index,role ->
        val version = s.profile.obj(role).obj("avatar").long("version")
        LaunchedEffect(gate,role,version) {
            images.remove(index)
            if (version > 0) try {
                val raw = gate.avatar(role,version)
                images[index] = withContext(Dispatchers.Default) {
                    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeByteArray(raw,0,raw.size,bounds)
                    require(bounds.outWidth in 1..512 && bounds.outHeight in 1..512)
                    requireNotNull(BitmapFactory.decodeByteArray(raw,0,raw.size)).asImageBitmap()
                }
            } catch (e:Exception) { ensureActive() } // Retain the built-in cameo when offline.
        }
    }
    return images
}

@Composable fun ProfileEditor(s: CompanionState) {
    val gate = s.api ?: return
    val scope = rememberCoroutineScope()
    val resolver = LocalContext.current.contentResolver
    var editing by remember(gate) { mutableStateOf(false) }
    var busy by remember(gate) { mutableStateOf(false) }
    var chosen by remember(gate) { mutableStateOf("") }
    fun save(op: suspend () -> Obj) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                val profile = op()
                if (s.api === gate && profile.long("revision") >= s.profile.long("revision"))
                    s.content["profile"] = profile
            } catch (e:Exception) {
                ensureActive()
                if (s.api !== gate) return@launch
                if (e is Status && e.code == 409) {
                    s.load("profile")
                    s.tell("资料已在别处更新，请重新编辑")
                } else s.tell("保存失败，请检查名称或图片格式")
            } finally { busy = false }
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        val role = chosen
        chosen = ""
        if (uri?.scheme == "content" && role.isNotBlank() && s.api === gate) save {
            withContext(Dispatchers.IO) {
                val mime = requireNotNull(resolver.getType(uri))
                require(mime in listOf("image/jpeg","image/png","image/webp"))
                val raw = requireNotNull(resolver.openInputStream(uri)).use { readBounded(it,4194304) }
                gate.upload("profile/$role/avatar","PUT",mime,raw)
            }
        }
    }
    Entry("名字与头像",if (editing) "收起" else s.userName) { editing = !editing }
    if (!editing) return
    Txt("仅修改显示资料。选图后会上传至网关并居中裁剪，最多 4 MB。",13,Muted)
    val profile = s.profile
    listOf("assistant","user").forEachIndexed { i,role ->
        val person = profile.obj(role)
        var name by remember(gate,person.str("name")) { mutableStateOf(person.str("name")) }
        Row(Modifier.padding(top=12.dp)) {
            Art(i,Modifier.size(48.dp))
            Spacer(Modifier.width(10.dp))
            OutlinedTextField(name,{ name = it },Modifier.weight(1f),singleLine=true,
                label={ Text(if (i == 0) "对方名字" else "我的名字") },enabled=!busy)
        }
        Row {
            TextButton(enabled=!busy,onClick={
                val body = buildJsonObject {
                    put("revision",profile.long("revision"))
                    put(role,buildJsonObject { put("name",if (name.isBlank()) JsonNull else JsonPrimitive(name.trim())) })
                }
                save { gate.call("profile","PUT",body) }
            }) { Text(if (name.isBlank()) "恢复默认名" else "保存名字") }
            TextButton(enabled=!busy,onClick={ chosen = role; picker.launch("image/*") }) { Text("换头像") }
            if (person.obj("avatar").isNotEmpty()) TextButton(enabled=!busy,onClick={
                save { gate.call("profile/$role/avatar","DELETE") }
            }) { Text("恢复头像") }
        }
    }
}
