package app.ccr.mobile

import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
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
        fun advance(frames: Int = 14) {
            repeat(frames) { settle(33); view.draw(canvas) }
        }
        fun captureFrame(hold: Int = 0) {
            view.draw(canvas)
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
            repeat(11) { settle(33); captureFrame(); sample() }
            captureFrame(hold)
        }
        fun nextTop() = getNode(view,"已经插好").boundsInRoot.top
        advance()
        val start = nextTop()
        val summary = getNode(view,"展开思考摘要").boundsInRoot
        val heart = getNode(view,"展开手写思考").boundsInRoot
        assertTrue(summary.left >= getNode(view,"白色洋桔梗").boundsInRoot.right)
        assertTrue(summary.right <= heart.left && heart.right <= view.width)
        captureFrame(16)
        val points = mutableListOf<Float>()
        motion("展开手写思考",24) { points += nextTop() }
        val end = nextTop()
        assertTrue("Expected in-between layouts: $points",points.any { it > start && it < end })
        assertTrue("No overshoot: $points",points.zipWithNext().all { (a,b) -> b >= a-1f })
        motion("展开思考摘要",31)
        val both = nextTop()
        assertTrue(both > end)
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
        bmp.recycle()
        assertTrue(getNode(view,"陪我走走吧").boundsInRoot.height > 0)
        controller.pause().stop().destroy()
    }
}
