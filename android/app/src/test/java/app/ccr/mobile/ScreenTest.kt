package app.ccr.mobile

import android.graphics.Bitmap
import android.graphics.Canvas
import android.os.Looper
import android.view.View
import android.view.MotionEvent
import android.view.inspector.WindowInspector
import androidx.compose.ui.node.RootForTest
import androidx.compose.ui.semantics.*
import androidx.core.view.descendants
import android.view.ViewGroup
import java.io.File
import java.time.Duration
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

abstract class ScreenFixture {
    protected fun getNode(view: View, label: String): SemanticsNode {
        val root = (view as ViewGroup).descendants.filterIsInstance<RootForTest>().first()
        val nodes = root.semanticsOwner.getAllSemanticsNodes(mergingEnabled = true)
        return nodes.firstOrNull { node ->
            node.config.getOrNull(SemanticsProperties.Text)?.any { label in it.text } == true ||
                node.config.getOrNull(SemanticsProperties.ContentDescription)?.contains(label) == true ||
                node.config.getOrNull(SemanticsActions.OnClick)?.label == label
        } ?: error("Missing $label")
    }

    protected fun press(view: View, label: String) {
        val click = getNode(view, label).config[SemanticsActions.OnClick]
        assertTrue(click.action?.invoke() == true)
        settle(600)
    }

    protected fun settle(ms: Long = 350) {
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(ms))
    }

    protected fun capture(view: View, name: String) {
        assertTrue(view.width > 0 && view.height > 0)
        val bmp = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        view.draw(Canvas(bmp))
        val out = File("build/reports/screens/$name.png")
        out.parentFile?.mkdirs()
        out.outputStream().use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bmp.recycle()
    }

}

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "zh-rCN-w320dp-h640dp-xhdpi")
class CompactScreenTest : ScreenFixture() {
    @Test fun compactChatAndLocalVersions() {
        val controller = Robolectric.buildActivity(MainActivity::class.java).setup()
        val activity = controller.get()
        val s = activity.state
        val view = activity.window.decorView
        repeat(40) {
            if (!s.ready) { Thread.sleep(25); settle(50) }
        }
        assertTrue(s.ready && s.demo)
        s.size = 21
        settle()
        capture(view, "COMPACT")
        val center = getNode(view,"Cynthia").boundsInRoot
        assertTrue(getNode(view,"缓存监控").boundsInRoot.right < center.left)
        assertTrue(center.right < getNode(view,"回复选项").boundsInRoot.left)
        press(view, "回复选项")
        assertEquals(Sheet.REPLIES,s.sheet)
        val first = requireNotNull(s.answerTarget)
        s.answer(first)
        settle()
        capture(view, "COMPACT_VERSION")
        s.openReplies()
        settle()
        val second = requireNotNull(s.answerTarget)
        assertEquals(2L, second.version)
        assertEquals(2,s.versions.size)
        val dialog = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
        capture(dialog,"SHEET_VERSIONS")
        s.answer(second,1)
        assertEquals(first.body,s.lines.last().body)
        assertEquals(3L,s.lines.last().version)
        s.composing="请停止"
        s.send()
        assertTrue(s.busy)
        s.stopReply()
        settle(800)
        assertTrue(s.lines.last().mine)
        assertFalse(s.busy)
        s.demoQuestion()
        settle(700)
        capture(view,"ASK_COMPACT")
        assertTrue(getNode(view,"自己填写答案").boundsInRoot.bottom <= view.height)
        press(view,"跳过这个问题")
        controller.pause().stop().destroy()
    }

}

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "zh-rCN-w420dp-h933dp-xxhdpi")
class ScreenTest : ScreenFixture() {
    @Test fun demoScreensAndReply() {
        val controller = Robolectric.buildActivity(MainActivity::class.java).setup()
        val activity = controller.get()
        val s = activity.state
        val view = activity.window.decorView
        repeat(40) {
            if (!s.ready) { Thread.sleep(25); settle(50) }
        }
        settle()
        assertTrue(s.ready && s.demo)
        assertEquals("Lune", activity.applicationInfo.loadLabel(activity.packageManager).toString())
        assertEquals("app.ccr.mobile",activity.packageName)
        assertEquals("Lune", channel("cynthia"))
        assertEquals("m9", s.latest?.str("message_id"))
        capture(view, "CHAT")
        val bothWidth = getNode(view,"白色洋桔梗").boundsInRoot.width
        val initialLines = s.lines
        val message = initialLines.single { it.id == "m7" }
        for (star in listOf(true,false)) {
            val single = if (star) message.copy(body=message.present(s.thoughtTag).preview)
                else message.copy(summary="")
            s.lines = initialLines.map { if (it == message) single else it }
            settle()
            // Draw the new lazy item before reading its layout coordinates.
            capture(view, if (star) "STAR_CORNER" else "HEART_CORNER")
            settle()
            val bubble = getNode(view,"白色洋桔梗").boundsInRoot
            val mark = getNode(view,if (star) "展开思考摘要" else "展开手写思考").boundsInRoot
            assertEquals(bubble.right,mark.center.x,1f)
            assertEquals(bubble.top,mark.center.y,1f)
            assertEquals(bothWidth,bubble.width,1f)
            // Hit-test the painted corner, including the part just above the border.
            val down = android.os.SystemClock.uptimeMillis()
            for (action in listOf(MotionEvent.ACTION_DOWN, MotionEvent.ACTION_UP)) {
                val event = MotionEvent.obtain(down,down,action,mark.center.x,mark.center.y - 3f,0)
                view.dispatchTouchEvent(event)
                event.recycle()
            }
            settle()
            press(view, if (star) "收起思考摘要" else "收起手写思考")
        }
        s.lines = initialLines
        settle()
        val before = getNode(view,"已经插好").boundsInRoot.top
        fun countActions(): Int {
            val root = (view as ViewGroup).descendants.filterIsInstance<RootForTest>().first()
            return root.semanticsOwner.getAllSemanticsNodes(mergingEnabled=true).count {
                it.config.getOrNull(SemanticsActions.OnClick)?.label == "复制"
            }
        }
        assertEquals(0,countActions())
        press(view,"白色洋桔梗")
        assertNull(s.sheet)
        assertEquals(1,countActions())
        getNode(view,"展开手写思考")
        getNode(view,"展开思考摘要")
        getNode(view,"删除整轮对话")
        capture(view,"BUBBLE_ACTIONS")
        val original = s.lines
        press(view,"删除整轮对话")
        val confirmDelete = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
        getNode(confirmDelete,"确认删除")
        press(confirmDelete,"取消")
        assertEquals(original,s.lines)
        press(view,"那就好")
        assertEquals(1,countActions())
        getNode(view,"收起消息操作")
        press(view,"那就好")
        assertEquals(0,countActions())
        capture(view,"ACTIONS_CLOSED")
        assertEquals(before, getNode(view,"已经插好").boundsInRoot.top, 1f)
        press(view,"白色洋桔梗")
        assertEquals(1,countActions())
        press(view,"展开手写思考")
        assertEquals(0,countActions())
        capture(view,"HEART")
        val noteBottom = getNode(view,"替她挑一束").boundsInRoot.bottom
        val belowHeart = getNode(view,"已经插好").boundsInRoot.top
        assertTrue(belowHeart > before && belowHeart >= noteBottom)
        press(view,"展开思考摘要")
        capture(view,"BOTH")
        val summary = getNode(view,"她上次说过").boundsInRoot
        val heart = getNode(view,"替她挑一束").boundsInRoot
        assertTrue(heart.top >= summary.bottom && getNode(view,"已经插好").boundsInRoot.top >= heart.bottom)
        press(view,"收起手写思考")
        capture(view,"THOUGHT")
        getNode(view,"展开手写思考")
        val note = getNode(view,"她上次说过")
        val after = getNode(view,"已经插好").boundsInRoot.top
        assertTrue("before=$before after=$after note=${note.boundsInRoot}",after > before && after >= note.boundsInRoot.bottom)
        press(view, "收起思考摘要")
        capture(view, "NOTES_CLOSED")
        assertEquals(before, getNode(view,"已经插好").boundsInRoot.top, 1f)
        press(view,"白色洋桔梗")
        press(view,"复制")
        val clip = activity.getSystemService(android.content.ClipboardManager::class.java).primaryClip
        assertEquals("又是你喜欢的白色洋桔梗？",clip?.getItemAt(0)?.text?.toString())
        assertEquals(0,countActions())
        for ((label, sheet) in listOf("此刻的心情" to Sheet.MOOD, "32,768" to Sheet.USAGE)) {
            press(view, label)
            assertEquals(sheet, s.sheet)
            val dialog = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
            getNode(dialog, if (sheet == Sheet.MOOD) "驱动力" else "首字延迟")
            capture(dialog, "SHEET_" + sheet.name)
            s.back()
            settle()
        }
        press(view, "添加")
        assertTrue(s.plus)
        capture(view, "ADD")
        s.back()
        settle()
        press(view,"通话")
        assertEquals(Sheet.VOICE,s.sheet)
        val voice = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
        getNode(voice,"开始对话")
        capture(voice,"SHEET_VOICE")
        press(voice,"结束通话")
        assertNull(s.sheet)
        for (page in Screen.entries.drop(1)) {
            if (page == Screen.DIARY) s.article = "diary/1"
            s.go(page)
            settle()
            assertEquals(page, s.page)
            capture(view, page.name)
            when (page) {
                Screen.BUDGET -> {
                    getNode(view,"限制后台花费")
                    getNode(view,"上游余额不足时暂停")
                    getNode(view,"保存后台预算")
                }
                Screen.HEALTH -> {
                    press(view,"查看示例")
                    getNode(view,"6248 步")
                    getNode(view,"7 小时 32 分")
                    capture(view,"HEALTH_SAMPLE")
                    press(view,"放入输入框")
                    val share = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
                    getNode(share,"健康数据会进入聊天")
                    press(share,"继续")
                    assertEquals(Screen.CHAT,s.page)
                    assertTrue(s.composing.contains("6248 步"))
                    assertEquals(9,s.lines.size)
                    s.composing=""
                }
                Screen.STYLE -> {
                    press(view,"手写思考标签")
                    val dialog = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
                    getNode(dialog,"<heart>写在这里的心声</heart>")
                    capture(dialog,"TAG_DIALOG")
                    val root = (dialog as ViewGroup).descendants.filterIsInstance<RootForTest>().first()
                    val field = root.semanticsOwner.getAllSemanticsNodes(mergingEnabled=true)
                        .single { it.config.contains(SemanticsActions.SetText) }
                    val replace = field.config[SemanticsActions.SetText].action
                    assertTrue(replace?.invoke(androidx.compose.ui.text.AnnotatedString("＜心声＞")) == true)
                    settle()
                    getNode(dialog,"<心声>写在这里的心声</心声>")
                    press(dialog,"保存")
                    assertEquals("心声",s.thoughtTag?.name)
                    assertEquals("心声",activity.getSharedPreferences("look",0).getString("tagName",null))
                    s.configureTag(true,"heart")
                }
                Screen.CHANNELS -> getNode(view,"允许主动发送")
                Screen.CACHE -> getNode(view,"最近回复的缓存")
                Screen.TOOLS -> getNode(view,"聊天工具授权")
                Screen.MEMORY -> getNode(view,"暂停记忆")
                else -> Unit
            }
        }
        s.go(Screen.CHAT)
        s.composing = "我的花开啦"
        settle()
        capture(view, "INPUT")
        press(view, "发送")
        settle(800)
        assertEquals(11, s.lines.size)
        assertNull(s.latest)
        assertTrue(s.lines.last().body.contains("窗边"))
        press(view,"我的花开啦")
        assertNull(s.sheet)
        press(view,"更多消息操作")
        assertEquals(Sheet.ACTIONS, s.sheet)
        val actions = WindowInspector.getGlobalWindowViews().last { it !== view && it.width > 0 }
        getNode(actions,"编辑重发")
        capture(view,"CHAT_ACTIONS")
        capture(actions,"SHEET_ACTIONS")
        press(actions,"引用回复")
        assertEquals("我的花开啦",s.quote?.body)
        s.composing = "明天再看"
        settle()
        capture(view,"QUOTE")
        press(view,"发送")
        settle(800)
        assertEquals(s.lines[9].id,s.lines[11].replyTo)
        s.remove(s.lines.last())
        settle()
        assertEquals(11,s.lines.size)
        s.go(Screen.SETTINGS)
        settle()
        press(view,"模拟主动来信")
        assertTrue(s.lines.last().proactive)
        assertEquals(Screen.CHAT,s.page)
        settle()
        capture(view,"LETTER")
        getNode(view,"主动来信")
        s.painting = true
        settle()
        capture(view,"PAINTING")
        getNode(view,"主动来信")
        s.painting = false
        s.composing = "还没写完的消息"
        val quotedLine = s.lines.last { !it.mine }
        s.quote = quotedLine
        val attachment = empty.text("name","周末路线.txt").text("mime","text/plain")
        s.upload = attachment
        s.demoQuestion()
        settle(700)
        getNode(view,"周末想去哪儿")
        capture(view,"ASK")
        val longRow = getNode(view,"先去花市").boundsInRoot
        val shortRow = getNode(view,"B. 山里").boundsInRoot
        assertTrue("long=$longRow short=$shortRow",longRow.height > shortRow.height)
        assertTrue(longRow.bottom <= getNode(view,"自己填写答案").boundsInRoot.top)
        press(view,"B. 山里")
        settle(800)
        assertTrue(s.openAsk.isEmpty())
        assertEquals(1L,s.lines.last { it.ask.isNotEmpty() }.ask.long("choice"))
        assertEquals("B. 山里", s.lines.last { it.mine }.body)
        assertTrue(s.lines.last { it.mine }.replyTo.isEmpty())
        assertTrue(s.lines.last { it.mine }.attachment.isEmpty())
        assertEquals(attachment,s.upload)
        assertEquals(quotedLine,s.quote)
        assertEquals("还没写完的消息",s.composing)
        press(view,"工具记录")
        getNode(view,"提问 · 已完成")
        s.demoQuestion()
        settle(700)
        val write = getNode(view,"自己填写答案").config[SemanticsActions.SetText]
        assertTrue(write.action?.invoke(androidx.compose.ui.text.AnnotatedString("B. 山里")) == true)
        settle()
        activity.onBackPressedDispatcher.onBackPressed()
        settle()
        press(view,"继续回答")
        press(view,"发送回答")
        settle(800)
        assertTrue(s.openAsk.isEmpty())
        assertEquals(kotlinx.serialization.json.JsonNull,s.lines.last { it.ask.isNotEmpty() }.ask["choice"])
        assertEquals("还没写完的消息",s.composing)
        s.demoQuestion()
        settle(700)
        press(view,"跳过这个问题")
        assertTrue(s.openAsk.isEmpty())
        assertEquals("dismissed",s.lines.last().ask.str("state"))
        controller.pause().stop().destroy()
    }

}

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "zh-rCN-w420dp-h933dp-xxhdpi")
class ToolScreenTest : ScreenFixture() {
    @Test fun toolsInConversation() {
        org.robolectric.shadows.ShadowChoreographer.setPaused(true)
        org.robolectric.shadows.ShadowChoreographer.setFrameDelay(Duration.ofMillis(16))
        val controller = Robolectric.buildActivity(MainActivity::class.java).setup()
        val s = controller.get().state
        val view = controller.get().window.decorView
        repeat(40) { if (!s.ready) { Thread.sleep(25); settle(50) } }
        assertTrue(s.demo && s.ready)
        val bitmap = Bitmap.createBitmap(view.width,view.height,Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        fun advance() { repeat(14) { settle(33); view.draw(canvas) } }
        fun tap(label: String) {
            assertTrue(getNode(view,label).config[SemanticsActions.OnClick].action?.invoke() == true)
            advance()
        }
        s.go(Screen.SETTINGS)
        advance()
        assertTrue(getNode(view,"模拟工具调用").config[SemanticsActions.OnClick].action?.invoke() == true)
        repeat(32) { settle(33) }
        capture(view,"TOOLS_LIVE")
        assertEquals(s.liveTools.toString(),2,s.liveTools.size)
        getNode(view,"正在看日程")
        getNode(view,"查天气 · 已完成")
        settle(1200)
        advance()
        assertTrue(s.liveTools.isEmpty())
        val toolHeader = getNode(view,"使用了 2 个工具 · 1.8 秒")
        assertTrue(toolHeader.boundsInRoot.bottom <= getNode(view,"明天下午三点去看展").boundsInRoot.top)
        capture(view,"TOOLS_CLOSED")
        tap("使用了 2 个工具")
        capture(view,"TOOLS_STEPS")
        tap("展开工具详情 · 查天气")
        getNode(view,"杭州，午后有小雨")
        capture(view,"TOOLS_RESULT")
        tap("展开工具详情 · 看日程")
        getNode(view,"15:00 · 看展")
        tap("使用了 2 个工具")
        s.demoTools()
        settle(300)
        s.stopReply()
        settle(2000)
        assertTrue(s.liveTools.isEmpty() && !s.busy && s.lines.last().mine)
        bitmap.recycle()
        controller.pause().stop().destroy()
    }
}
