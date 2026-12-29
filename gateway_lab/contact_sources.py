"""Opt-in local signals. Never run a scheduled job, push notification or Ombre search."""

from datetime import datetime

from cynthia.outreach import TZ


async def diary_signal(now):
    from gateway import diary

    if not diary.is_enabled():
        raise RuntimeError("Diary disabled")
    rows, _ = await diary.list_entries(limit=10)
    found = False
    for entry in rows:
        at = datetime.fromisoformat(entry["created_at"])
        if at.tzinfo is None:
            at = at.replace(tzinfo=TZ)
        if 0 <= now - at.timestamp() < 86400:
            if "待跟进" in entry["tags"]:
                return "follow_up"
            found = True
    return "context" if found else "clear"


async def reminder_signal(now):
    from gateway.db import get_db

    async with get_db().execute("""
        SELECT 1 FROM reminders r JOIN scheduled_jobs j ON j.id=r.job_id
        WHERE r.status='active' AND j.enabled=1 AND j.status='active'
        AND CAST(strftime('%s',j.next_run_at) AS INTEGER) BETWEEN ? AND ? LIMIT 1""", (int(now), int(now + 3600))) as rows:
        return "due" if await rows.fetchone() else "clear"


def calendar_reader(load_intervals):
    """Use pre-authorized busy intervals only. Timestamps are Unix seconds."""
    async def calendar_signal(now):
        intervals = await load_intervals(now, now + 3600)
        upcoming = False
        for start, end in intervals:
            if not start < end:
                raise ValueError("Invalid calendar interval")
            if start <= now < end:
                return "busy"
            if now < start <= now + 3600:
                upcoming = True
        return "due" if upcoming else "clear"

    return calendar_signal


def memory_reader(load_snapshot):
    """The host supplies a read-only snapshot, never the live recall RPC."""
    async def memory_signal(now):
        snapshot = await load_snapshot()
        for item in snapshot:
            if item["resolved"] is False and item["review_at"] <= now < item["expires_at"]:
                return "follow_up"
        return "clear"

    return memory_signal
