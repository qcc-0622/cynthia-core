package app.ccr.mobile

import android.Manifest
import android.app.Notification
import android.app.NotificationManager
import android.app.job.JobScheduler
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class AlertTest {
    @Test fun notificationsRespectCursorAndPairing() {
        val ctx = RuntimeEnvironment.getApplication()
        shadowOf(ctx).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        val jobs = ctx.getSystemService(JobScheduler::class.java)
        val manager = ctx.getSystemService(NotificationManager::class.java)
        manager.cancelAll()
        assertNull(Alerts.generation(ctx))
        Alerts.enable(ctx,4)
        val key = Alerts.generation(ctx)!!
        assertTrue(jobs.allPendingJobs.any { it.isPeriodic && it.isPersisted })
        assertFalse(Alerts.post(ctx,key,4))
        Alerts.chatVisible=true
        assertFalse(Alerts.post(ctx,key,5))
        Alerts.chatVisible=false
        assertTrue(Alerts.post(ctx,key,5))
        assertFalse(Alerts.post(ctx,key,5))
        val notice = manager.activeNotifications.single().notification
        assertEquals("有新的主动来信",notice.extras.getCharSequence(Notification.EXTRA_TEXT))
        assertEquals(Notification.VISIBILITY_PRIVATE,notice.visibility)
        Alerts.seen(ctx,6)
        assertTrue(manager.activeNotifications.isEmpty())
        assertFalse(Alerts.post(ctx,key,6))
        Vault(ctx).clear()
        assertTrue(jobs.allPendingJobs.none { it.service.className == AlertJob::class.java.name })
        Alerts.enable(ctx,0)
        assertFalse(Alerts.post(ctx,key,8))
        Alerts.disable(ctx)
    }

    @Test fun letterKeepsTheLastChatReceipt() {
        val first = Line("a","turn",5,false,"reply",1)
        val next = """{"id":"b","role":"assistant","source":"initiative:telegram"}""".parse().line()
        assertTrue(next.proactive)
        val bill = """{"message_id":"a","version":1}""".parse()
        assertEquals(bill,listOf(first,next).receipt(bill))
    }
}
