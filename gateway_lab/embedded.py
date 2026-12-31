"""Optional integration experiment. Import only inside an isolated Gateway process."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request

from cynthia.api import MAX_SEQ, create_app
from .compat import CompatibleChat, validate_clients
from .report import combined_report

PREFIX = "/api/companion"


def gateway_reads():
    """Private companion reads use the same Gateway repositories as the admin UI."""
    from gateway import diary
    from gateway.routers import usage_api

    router = APIRouter()

    def diary_available():
        if not diary.is_enabled():
            raise HTTPException(404)

    @router.get("/diary")
    async def entries(limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0, le=MAX_SEQ),
                      tag: str = Query("", max_length=80), q: str = Query("", max_length=120)):
        diary_available()
        rows, total = await diary.list_entries(limit, offset, tag=tag, q=q)
        return {"entries": [{k: v for k, v in item.items() if k != "content"} for item in rows],
                "total": total}

    @router.get("/diary/{slug}")
    async def detail(slug: str):
        diary_available()
        if len(slug) > 256 or (slug.isdigit() and
                              (not slug.isdecimal() or len(slug) > 19 or int(slug) > MAX_SEQ)):
            raise HTTPException(404)
        item = await diary.get_entry(slug)
        if item is None:
            raise HTTPException(404)
        return item

    @router.get("/usage/daily")
    async def daily(request: Request, days: int = Query(14, ge=1, le=usage_api.MAX_DAYS),
                    day_start_hour: int = Query(5, ge=0, le=23)):
        return await combined_report(request.app.state.runtime.store, days, day_start_hour)

    return router


def mount_companion(host, *, path, bindings, owner, services, compat_clients=None, outreach=None,
                    enable_ccr_delivery=False, telegram=None, private_bots=(), health=None, asr=None):
    """Mount before startup. One public listener, one chat worker, one life clock."""
    from gateway import auth, db

    compat_clients = dict(compat_clients or {})
    if compat_clients:
        if services is None:
            raise ValueError("Compatibility clients require gateway receipts")
        validate_clients(compat_clients, {*bindings, auth.GATEWAY_API_KEY}, set(bindings.values()))

    path = Path(path).resolve()
    if path == Path(db.DB_PATH).resolve():
        raise ValueError("Use a separate file for the companion schema")
    if getattr(host.state, "companion", None) is not None:
        raise ValueError("Companion already installed")
    companion = create_app(path, bindings, services=services, life_binding=owner,
                           owner_reads=gateway_reads(), outreach=outreach,
                           enable_ccr_delivery=enable_ccr_delivery, telegram=telegram, private_bots=private_bots,
                           health=health, asr=asr)
    original = host.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        # FastAPI does not start the lifespans of mounted subapplications.
        async with original(app) as state, companion.router.lifespan_context(companion):
            yield state

    if compat_clients:
        host.add_middleware(CompatibleChat, clients=compat_clients, companion=companion)
    host.mount(PREFIX, companion)
    host.state.companion = companion
    host.router.lifespan_context = lifespan
