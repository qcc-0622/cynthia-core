package app.ccr.mobile

import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import android.view.inspector.WindowInspector
import androidx.compose.ui.node.RootForTest
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.semantics.getAllSemanticsNodes
import androidx.core.view.descendants
import kotlinx.serialization.json.*
import androidx.compose.ui.semantics.SemanticsActions
import java.io.File
import java.time.Duration
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "zh-rCN-w420dp-h933dp-xxhdpi")
class MotionTest : ScreenFixture() {
    private fun click(view: View, label: String) {
        assertTrue(getNode(view,label).config[SemanticsActions.OnClick].action?.invoke() == true)
    }

    // Exercise the same JPEG path as a picked photo with the bundled flower artwork.
    private fun flower(view: View): Obj {
        val art = android.graphics.BitmapFactory.decodeResource(view.resources,R.drawable.cameos)
        val photo = Bitmap.createBitmap(800,1200,Bitmap.Config.ARGB_8888)
        val canvas = Canvas(photo)
        val paint = android.graphics.Paint(android.graphics.Paint.FILTER_BITMAP_FLAG)
        paint.shader = android.graphics.LinearGradient(0f,0f,800f,1200f,0xfff6eee5.toInt(),
            0xffbf9fae.toInt(),android.graphics.Shader.TileMode.CLAMP)
        canvas.drawPaint(paint)
        paint.shader=null
        canvas.drawBitmap(art,android.graphics.Rect(627,627,1254,1254),
            android.graphics.Rect(40,240,760,960),paint)
        val out = java.io.ByteArrayOutputStream()
        photo.compress(Bitmap.CompressFormat.JPEG,88,out)
        photo.recycle()
        return buildJsonObject {
            put("name","白色洋桔梗.jpg")
            put("mime","image/jpeg")
            put("data",android.util.Base64.encodeToString(out.toByteArray(),android.util.Base64.NO_WRAP))
        }
    }

    @Test fun notesReflowAndTabsKeepState() {
        org.robolectric.shadows.ShadowChoreographer.setPaused(true)
        org.robolectric.shadows.ShadowChoreographer.setFrameDelay(Duration.ofMillis(16))
        // Android test images may globally disable animation. Exercise the normal device setting.
        android.provider.Settings.Global.putFloat(org.robolectric.RuntimeEnvironment.getApplication().contentResolver,
            android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
        val controller = Robolectric.buildActivity(MainActivity::class.java).setup()
        val s = controller.get().state
        val view = controller.get().window.decorView
        repeat(40) { if (!s.ready) { Thread.sleep(25); settle(50) } }
        settle()
        assertTrue(s.ready && s.demo)
        val record = System.getenv("LUNE_CAPTURE_MOTION") == "1"
        val folder = File("build/reports/motion")
        if (record) folder.mkdirs()
        var frame = 0
        val bmp = Bitmap.createBitmap(840,1866,Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bmp)
        canvas.scale(bmp.width.toFloat()/view.width,bmp.height.toFloat()/view.height)
        fun dialog() = WindowInspector.getGlobalWindowViews().lastOrNull { it !== view && it.width > 0 }
        fun draw() {
            view.draw(canvas)
            dialog()?.draw(canvas)
        }
        fun advance(frames: Int = 14) {
            repeat(frames) { settle(33); draw() }
        }
        fun captureFrame(hold: Int = 0) {
            draw()
            if (!record) return
            val data = java.io.ByteArrayOutputStream()
            bmp.compress(Bitmap.CompressFormat.PNG,100,data)
            val encoded = data.toByteArray()
            repeat(hold+1) {
                File(folder, (frame++).toString().padStart(4,'0')+".png").writeBytes(encoded)
            }
        }
        fun motion(label: String, hold: Int = 16, sample: () -> Unit = {}) {
            click(view,label)
            repeat(14) { settle(33); captureFrame(); sample() }
            captureFrame(hold)
        }
        fun nextTop() = getNode(view,"已经插好").boundsInRoot.top
        advance()
        val start = nextTop()
        val summary = getNode(view,"展开思考摘要").boundsInRoot
        val heart = getNode(view,"展开手写思考").boundsInRoot
        val bubble = getNode(view,"白色洋桔梗").boundsInRoot
        for (mark in listOf(summary, heart)) {
            assertTrue(mark.left >= bubble.left && mark.right <= bubble.right)
            assertTrue(mark.top >= bubble.top && mark.bottom <= bubble.bottom)
            assertTrue(mark.center.y <= bubble.center.y)
        }
        assertTrue(summary.right <= heart.left)
        captureFrame(16)
        val points = mutableListOf<Float>()
        motion("展开手写思考",24) { points += nextTop() }
        val end = nextTop()
        assertTrue("Expected in-between layouts: $points",points.any { it > start && it < end })
        assertTrue("No overshoot: $points",points.zipWithNext().all { (a,b) -> b >= a-1f })
        // A bottom-anchored thread makes room by moving earlier rows up.
        val anchorBefore = getNode(view,"白色洋桔梗").boundsInRoot
        motion("展开思考摘要",31)
        val both = nextTop()
        val summaryOpen = getNode(view,"她上次说过").boundsInRoot
        val heartOpen = getNode(view,"替她挑一束").boundsInRoot
        assertTrue(summaryOpen.height > 0 && summaryOpen.bottom <= heartOpen.top)
        assertTrue(heartOpen.height > 0 && heartOpen.bottom <= both)
        val anchorAfter = getNode(view,"白色洋桔梗").boundsInRoot
        assertTrue(anchorAfter.bottom <= summaryOpen.top)
        assertTrue(both - anchorAfter.bottom > end - anchorBefore.bottom)
        motion("收起思考摘要")
        assertEquals(end,nextTop(),1f)
        motion("收起手写思考")
        assertEquals(start,nextTop(),1f)
        motion("添加")
        motion("关闭菜单",6)
        motion("生活")
        assertEquals(Screen.TODAY,s.page)
        motion("日记")
        assertEquals(Screen.JOURNAL,s.page)
        motion("设置")
        assertEquals(Screen.SETTINGS,s.page)
        motion("外观与字体")
        assertEquals(Screen.STYLE,s.page)
        motion("返回",8)
        motion("聊天",18)
        assertEquals(Screen.CHAT,s.page)
        click(view,"展开手写思考")
        advance(3)
        click(view,"收起手写思考")
        advance()
        assertEquals(start,nextTop(),1f)
        click(view,"展开手写思考")
        advance()
        assertEquals(end,nextTop(),1f)
        s.go(Screen.TODAY)
        advance()
        s.go(Screen.CHAT)
        advance()
        getNode(view,"收起手写思考")
        assertEquals(end,nextTop(),1f)
        // A long note near the end of a scrolled thread should open at its beginning.
        val sample = s.lines
        val prior = List(26) { Line("old$it","old",it.toLong(),false,"早些时候的话",1) }
        val long = "从这里开始，" + "走到下一盏路灯下。".repeat(100)
        s.lines = prior + Line("long","turn",30,false,"<heart>$long</heart>陪我走走吧。",1)
        advance()
        click(view,"展开手写思考")
        advance()
        capture(view,"LONG_NOTE")
        val anchor = getNode(view,"陪我走走吧").boundsInRoot
        val first = getNode(view,"从这里开始").boundsInRoot
        assertTrue("Long note lost its anchor: $anchor, $first", anchor.height > 0 && first.top > anchor.bottom)
        click(view,"收起手写思考")
        advance()
        assertTrue(getNode(view,"陪我走走吧").boundsInRoot.height > 0)

        s.lines = sample
        s.composing="今天的花开了。"
        s.upload=flower(view)
        advance()
        getNode(view,"草稿图片")
        click(view,"发送")
        advance(36)
        val thumb = getNode(view,"图片缩略图").boundsInRoot
        assertTrue(thumb.width > 0 && thumb.width < view.width)
        captureFrame(26)
        fun imageWidth(): Float? {
            val root = (dialog() as? android.view.ViewGroup)?.descendants?.filterIsInstance<RootForTest>()?.firstOrNull()
            return root?.semanticsOwner?.getAllSemanticsNodes(mergingEnabled=false)?.find {
                it.config.getOrNull(SemanticsProperties.ContentDescription)?.contains("全屏图片") == true
            }?.boundsInRoot?.width
        }
        val widths = mutableListOf<Float>()
        motion("放大图片",26) { imageWidth()?.let(widths::add) }
        assertTrue("No shared zoom: $widths",widths.any { it > thumb.width && it < view.width })
        assertEquals(view.width.toFloat(),widths.last(),1f)
        click(requireNotNull(dialog()),"查看完整图片")
        repeat(13) { settle(33);captureFrame() }
        captureFrame(14)
        click(requireNotNull(dialog()),"铺满屏幕")
        repeat(13) { settle(33);captureFrame() }
        captureFrame(12)
        click(requireNotNull(dialog()),"关闭图片")
        widths.clear()
        repeat(16) { settle(33);captureFrame();imageWidth()?.let(widths::add) }
        assertTrue("Missing reverse zoom: $widths",widths.any { it > thumb.width && it < view.width })
        assertNull(dialog())
        assertEquals(thumb,getNode(view,"图片缩略图").boundsInRoot)
        captureFrame(21)
        bmp.recycle()
        controller.pause().stop().destroy()
    }
}
