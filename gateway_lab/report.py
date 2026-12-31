"""Fold two disjoint sources through the original Gateway usage calculations."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def companion_rows(store, start):
    """Use reservation time for the business day. Keep unresolved bills visible."""
    since = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    groups = {}
    pending = {"chat": 0, "summary": 0, "mood": 0, "outreach": 0, "draft": 0}
    with store._transaction() as db:
        for row in db.execute(
            """SELECT purpose,created_at,state,charges,upstream,model,unit,
                      input,cache_read,cache_write,output,amount_micros
               FROM usage WHERE created_at>=?""", (since,)
        ):
            purpose = row["purpose"]
            if row["state"] != "settled":
                pending[purpose] += 1
                continue
            hour = datetime.fromisoformat(row["created_at"]).astimezone(TZ).isoformat()[:13]
            # Pooled receipts already sum the attempts. Count the children OR the parent.
            charges = json.loads(row["charges"]) if row["charges"] else [row]
            for item in charges:
                unit = item["unit"]
                if unit not in ("credits", "CNY"):
                    raise ValueError("Unexpected charge unit")
                upstream = item["upstream"] or "(unknown)"
                key = purpose, hour, upstream, item["model"], unit
                group = groups.setdefault(key, {
                    "dh": hour, "upstream": (upstream, unit), "model": item["model"],
                    "messages": 0, "input_tokens": 0, "output_tokens": 0,
                    "cache_write": 0, "cache_read": 0, "micros": 0,
                })
                group["messages"] += 1
                group["input_tokens"] += item["input"]
                group["output_tokens"] += item["output"]
                group["cache_read"] += item["cache_read"]
                group["cache_write"] += item["cache_write"]
                group["micros"] += item["amount_micros"]
        pending["asr"] = 0
        for row in db.execute("SELECT * FROM transcriptions WHERE created_at>=?", (since,)):
            if row["amount_micros"] is None:
                pending["asr"] += 1
                continue
            hour = datetime.fromisoformat(row["created_at"]).astimezone(TZ).isoformat()[:13]
            key = "asr", hour, row["provider"], row["engine"], "CNY"
            group = groups.setdefault(key, {
                "dh": hour, "upstream": (row["provider"], "CNY"), "model": row["engine"],
                "messages": 0, "input_tokens": 0, "output_tokens": 0,
                "cache_write": 0, "cache_read": 0, "micros": 0,
            })
            group["messages"] += 1
            group["micros"] += row["amount_micros"]
    by_purpose = {key: [] for key in pending}
    totals = {p: {"CNY": 0, "credits": 0} for p in by_purpose}
    for (purpose, _, _, _, unit), group in groups.items():
        micros = group.pop("micros")
        totals[purpose][unit] += micros
        by_purpose[purpose].append({**group, "cost": micros / 1_000_000})
    return by_purpose, pending, totals


def _fold(api, rows, today, days, now, hour, credits):
    # A route can change its currency over time. Keep (route, unit) paired
    # until after the Gateway has split credits out of the CNY charts.
    day_rows, hours = api.fold_rows(rows, today, hour, exclude_hourly=credits)
    result = api.build_payload(day_rows, hours, today, days, now, hour, credit_upstreams=credits)
    for day in result["daily"]:
        for model in day["models"]:
            model["upstream"] = model["upstream"][0]
    result["credits"]["upstreams"] = sorted(name for name, _ in credits)
    return result


async def combined_report(store, days, day_start_hour):
    from gateway import costs
    from gateway.routers import usage_api as api

    now = datetime.now(TZ)
    today = api.business_today(now, day_start_hour)
    first = today - timedelta(days=days-1)
    start = datetime.combine(first, datetime.min.time(), TZ).replace(hour=day_start_hour)
    archive = await api.fetch_dh_rows(start.isoformat()[:13])
    historical_credits = set(costs.credit_upstreams())
    rows = []
    for item in archive:
        name = item["upstream"]
        unit = "credits" if name in historical_credits else "CNY"
        rows.append({**dict(item), "upstream": (name, unit)})
    extra, pending, totals = await asyncio.to_thread(companion_rows, store, start)
    rows.extend(extra["chat"])
    credits = {(name, "credits") for name in historical_credits}
    credits.update(r["upstream"] for r in rows if r["upstream"][1] == "credits")
    result = _fold(api, rows, today, days, now, day_start_hour, credits)
    result.update(source="gateway_archive+companion", pending=pending,
                  companion_amount_micros=totals)
    for purpose in ("summary", "mood", "outreach", "draft", "asr"):
        calls = extra[purpose]
        pool = {r["upstream"] for r in calls if r["upstream"][1] == "credits"}
        result[purpose + "_usage"] = _fold(api, calls, today, days, now, day_start_hour, pool)
    return result
