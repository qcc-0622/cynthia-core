"""On-demand, owner-only Health Kit REST sample reads. No automatic memory or log writes."""
import asyncio
import math
import time
from datetime import datetime
from urllib.parse import quote

import httpx

from .outreach import TZ

FIELDS = {"steps":"steps", "sleep":"sleep_type", "heart":"bpm", "oxygen":"saturation"}


def _seconds(value):
    stamp = int(value)
    if stamp >= 10**17:
        return stamp/1e9
    if stamp >= 10**11:
        return stamp/1000
    return stamp


def extract(kind, points, start, end, *, asleep_codes=()):
    """Accept only named fields and non-overlapping intervals from one configured collector."""
    items = {}
    for point in points:
        try:
            a = _seconds(point["startTime"])
            b = _seconds(point.get("endTime",point["startTime"]))
            if not start <= a <= b <= end:
                continue
            raw = next(x for x in point["value"] if x["fieldName"] == FIELDS[kind])
            value = float(raw.get("floatValue",raw.get("integerValue")))
            if math.isfinite(value):
                items[a,b] = value
        except (StopIteration,TypeError,ValueError,KeyError,OverflowError):
            continue
    if not items:
        return None
    if kind == "heart":
        values = [v for v in items.values() if 20 <= v <= 260]
        return round(sum(values)/len(values)) if values else None
    if kind == "oxygen":
        return next((items[k] for k in sorted(items, reverse=True) if 0 < items[k] <= 100),None)
    last = start
    total = 0
    for a,b in sorted(items):
        value = items[a,b]
        if kind == "steps":
            if not 0 <= value <= 200000 or not value.is_integer() or a < last:
                return None
            total += int(value)
        elif value in asleep_codes:
            total += max(0,b-max(last,a))
        else:
            continue
        last = max(b,last)
    if kind == "steps":
        return total if total <= 200000 else None
    return round(total/60) if total else None


class HuaweiHealth:
    """Token provider belongs to the host. Never accept a URL or token from the phone."""
    def __init__(self, token_provider, collectors, *, asleep_codes=(), transport=None):
        if not collectors or not set(collectors) <= FIELDS.keys() or not callable(token_provider):
            raise ValueError("Invalid Health Kit sources")
        if "sleep" in collectors and (not asleep_codes or any(type(code)!=int for code in asleep_codes)):
            raise ValueError("Specify the collector's sleep stage codes, excluding awake time")
        if any(not isinstance(v,str) or not v.strip() or v in (".","..") for v in collectors.values()):
            raise ValueError("Invalid collector identifier")
        self.asleep_codes = frozenset(asleep_codes)
        self.collectors = dict(collectors)
        self.token = token_provider
        self.transport = transport

    async def read(self):
        token = await self.token()
        if not isinstance(token,str) or not token.strip():
            raise ValueError("Health authorization missing")
        now = int(time.time())
        local = datetime.fromtimestamp(now,TZ)
        midnight = local.replace(hour=0,minute=0,second=0).timestamp()
        async with httpx.AsyncClient(base_url="https://health-api.cloud.huawei.com/healthkit/v1/",
                headers={"Authorization":"Bearer "+token},transport=self.transport,trust_env=False,
                follow_redirects=False,timeout=12) as client:
            async def read_one(kind):
                if kind not in self.collectors:
                    return None
                start = int(midnight if kind=="steps" else now-86400)
                collector = quote(self.collectors[kind],safe="")
                path = f"dataCollectors/{collector}/sampleSets/{start*1000000000}-{now*1000000000}"
                response = await client.get(path)
                response.raise_for_status()
                data = response.json()
                if data.get("nextPageToken"):
                    raise ValueError("Incomplete sample window")
                return extract(kind,data.get("samplePoints",[]),start,now,asleep_codes=self.asleep_codes)
            steps,sleep,heart,oxygen = await asyncio.gather(*(read_one(k) for k in FIELDS))
        return {"as_of":local.isoformat(),"steps":steps,"sleep_minutes":sleep,"bpm":heart,"oxygen":oxygen}
