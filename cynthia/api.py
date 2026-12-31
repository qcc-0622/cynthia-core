"""Authenticated local HTTP interface for one private conversation."""

import asyncio
import fcntl
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import audio, voice, asks, controls, delivery, initiative, media, profile, quotes, tools
from .telegram import Telegram
from .integration import Services
from .life import InvalidOutreach, SettingsChanged, SettingsUpdate, UnknownModel
from .outreach import Adapters
from .runtime import Model, Runtime, mock_model
from .store import GatewayPrivacy, Conflict, CursorExpired, InvalidCursor, NotFound, StaleTurn, Store

MAX_SEQ = 2**63 - 1
SERVER_VERSION = "0.9.1"
bearer = HTTPBearer(auto_error=False)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    client_message_id: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=16384)
    attachment: media.Attachment | None = None
    replace: media.Replacement | None = None
    reply_to: str | None = Field(default=None, min_length=1, max_length=128)
    quote: quotes.Quote | None = None
    ask_answer: asks.Answer | None = None

    @model_validator(mode="after")
    def consistent_quote(self):
        if self.ask_answer and self.replace:
            raise ValueError("An answer cannot edit an earlier message")
        if self.quote and self.reply_to is not None and self.reply_to != self.quote.source_message_id:
            raise ValueError("reply_to differs from the quoted message")
        return self

    @field_validator("client_message_id", "content", "reply_to")
    @classmethod
    def validate_text(cls, value):
        if value is not None:
            if not value.strip():
                raise ValueError("Empty text")
            value.encode("utf-8")
        return value


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    q: str = Field(min_length=1, max_length=128)
    before_seq: int = Field(default=MAX_SEQ, ge=1, le=MAX_SEQ)


class Regenerate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    version: int = Field(ge=1, le=MAX_SEQ)


class SelectAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1, le=MAX_SEQ)
    target_version: int = Field(ge=1, le=MAX_SEQ)


class MemorySetting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approval_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    approve: bool


class InvalidRange(Exception):
    pass


class Unauthorized(Exception):
    pass


class ApiError(Exception):
    """A documented error code with its HTTP status."""

    def __init__(self, status: int, code: str, retryable: bool = False):
        super().__init__(code)
        self.status, self.code, self.retryable = status, code, retryable


async def read_body(request: Request, limit: int, code: str) -> bytes:
    # Bound chunked uploads before decoding anything.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise ApiError(413, code)
        raw.extend(chunk)
    return bytes(raw)


def media_type(request: Request) -> str:
    return request.headers.get("content-type", "").partition(";")[0].strip().lower()


def sse(event: str, data: dict, event_id: int | None = None) -> str:
    prefix = "" if event_id is None else f"id: {event_id}\n"
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"{prefix}event: {event}\ndata: {payload}\n\n"


async def stream(runtime: Runtime, cursor: int, page: tuple[list, str | None],
                 signal: asyncio.Event, follow: bool):
    """Replay durable changes; deltas are disposable and never move the cursor."""
    last_attempt = None
    part = 0
    quoted = False
    seen_profile = getattr(runtime, "profile_revision", 0)
    while True:
        if getattr(runtime, "profile_revision", 0) != seen_profile:
            seen_profile = getattr(runtime, "profile_revision", 0)
            yield sse("profile.updated", {"revision": seen_profile})
        batch, live_attempt = page
        if batch:
            for row in batch:
                cursor = row["id"]
                yield sse(row["event"], row["data"], cursor)
        else:
            if not follow:
                return
            if live_attempt and runtime.active and runtime.attempt == live_attempt:
                turn_id = runtime.active[0]
                attempt = runtime.attempt
                if attempt != last_attempt:
                    last_attempt, part, quoted = attempt, 0, False
                quote = getattr(runtime, "quote", None)
                if not quoted and quote and quote["attempt_id"] == attempt:
                    quoted = True
                    yield sse("quote", quote)
                preview = runtime.preview
                for index in range(part, len(preview)):
                    if runtime.attempt != attempt:
                        break
                    part = index + 1
                    yield sse("text.delta", {
                        "turn_id": turn_id, "attempt_id": attempt,
                        "part": part, "text": preview[index],
                    })
            try:
                await asyncio.wait_for(signal.wait(), timeout=10)
            except TimeoutError:
                yield ": heartbeat\n\n"
        signal = runtime.changed
        try:
            page = await asyncio.to_thread(runtime.store.event_page, cursor)
        except CursorExpired:
            # Headers have been sent. Tell slow clients to refresh the snapshot.
            yield sse("sync.reset", {"reason": "cursor_expired"})
            return


def create_app(db_path: Path, bindings: dict[str, str], *, model: Model | None = None,
               services: Services | None = None, event_retention: int = 1000,
               life_binding: str | None = None, owner_reads: APIRouter | None = None,
               outreach: Adapters | None = None, enable_ccr_delivery: bool = False,
               telegram: Telegram | None = None, private_bots=(), health=None,
               asr: voice.Recognizer | None = None) -> FastAPI:
    if asr and life_binding is None:
        raise ValueError("Transcription requires an owner device")
    if model is not None and services is not None:
        raise ValueError("Configure only one inference source")
    tokens = dict(bindings)
    if not tokens or any(not k.strip() or not v.strip() for k, v in tokens.items()):
        raise ValueError("Configure a nonempty credential for each device")
    if owner_reads is not None and life_binding is None:
        raise ValueError("Private gateway reads require a bound owner")
    if life_binding is not None and list(tokens.values()).count(life_binding) != 1:
        raise ValueError("Life settings require exactly one bound device")
    if services and services.approval_binding is not None:
        if list(tokens.values()).count(services.approval_binding) != 1:
            raise ValueError("Approval requires exactly one bound device")
    db_path = Path(db_path).resolve()
    store = Store(db_path, event_retention=event_retention)
    store.life.capture = life_binding is not None
    store.ask_binding = life_binding
    if outreach is not None:
        outreach.validate(tokens, life_binding)
        store.life.adapters = outreach
    if enable_ccr_delivery:
        if "cynthia" not in store.life.adapters.endpoints:
            raise ValueError("CCR delivery requires the bound owner endpoint")
        store.life.routes["cynthia"] = "owner:" + life_binding
    bots = (*private_bots, *((telegram,) if telegram is not None else ()))
    if len({bot.channel for bot in bots}) != len(bots):
        raise ValueError("Only one private account per channel")
    for bot in bots:
        if (bot.channel not in ("qq","wechat","telegram")
                or bot.channel not in store.life.adapters.endpoints):
            raise ValueError("Each bot requires its own private endpoint")
        if getattr(bot, "allow_initiative", True):
            store.life.routes[bot.channel] = bot.route
    store.life.draft_models = services.draft_models if services and life_binding else ()
    store.life.review_models = services.outreach_models if services and life_binding else ()
    store.life.models = services.mood_models if services and life_binding else ()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (
            Path(str(db_path) + ".lock").open("a") as lock,
            ThreadPoolExecutor(max_workers=1) as writer,
        ):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Database already has a Core worker") from exc
            runtime = app.state.runtime = Runtime(store, model or mock_model, writer, services)
            await runtime.write(store.initialize, mode="integration" if services else "mock")
            async with asyncio.TaskGroup() as tasks:
                workers = [tasks.create_task(runtime.run(), name="cynthia-worker")]
                for bot in bots:
                    endpoint = store.life.adapters.endpoints[bot.channel]
                    workers.append(tasks.create_task(bot.poll(runtime, endpoint.binding), name=bot.channel+"-receive"))
                    workers.append(tasks.create_task(delivery.run(runtime,bot), name=bot.channel+"-deliver"))
                if life_binding is not None:
                    changed = app.state.life_changed = asyncio.Event()
                    workers.append(tasks.create_task(store.life.run(runtime, changed), name="life-clock"))
                    if services:
                        workers.append(tasks.create_task(store.life.analyze(runtime), name="mood-analysis"))
                if services:
                    workers.append(tasks.create_task(runtime.reconcile(), name="reconcile"))
                    if services.export_delay is not None:
                        workers.append(tasks.create_task(runtime.export(), name="memory-export"))
                try:
                    yield
                finally:
                    for worker in workers:
                        worker.cancel()
                    if bots:
                        await asyncio.gather(*workers,return_exceptions=True)
                        for bot in bots:
                            await bot.transport.aclose()

    app = FastAPI(title="Cynthia Core · local mock", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    def binding(auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        identity = tokens.get(auth.credentials) if auth else None
        if not identity:
            raise Unauthorized
        return identity

    errors = {
        Unauthorized: (401, "invalid_credentials"),
        RequestValidationError: (422, "invalid_input"),
        SettingsChanged: (409, "settings_changed"),
        UnknownModel: (422, "unknown_mood_model"),
        InvalidOutreach: (422, "invalid_contact_options"),
        GatewayPrivacy: (409, "gateway_archive_required"),
        Conflict: (409, "message_conflict"),
        StaleTurn: (409, "turn_changed_or_busy"),
        NotFound: (404, "not_found"),
        InvalidRange: (422, "invalid_input_range"),
        InvalidCursor: (422, "invalid_cursor"),
        CursorExpired: (410, "cursor_expired"),
        profile.ProfileChanged: (409, "profile_changed"),
        profile.InvalidImage: (422, "invalid_image"),
        quotes.QuoteMismatch: (422, "quote_mismatch"),
        asks.AskClosed: (409, "ask_closed"),
        asks.InvalidChoice: (422, "invalid_input"),
        ApiError: None,
    }

    async def on_error(request: Request, exc: Exception):
        if isinstance(exc, ApiError):
            status, code, retryable = exc.status, exc.code, exc.retryable
        else:
            (status, code), retryable = errors[type(exc)], False
        return JSONResponse(
            {"code": code, "retryable": retryable, "trace_id": uuid.uuid4().hex},
            status_code=status,
            headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
        )

    for error in errors:
        app.add_exception_handler(error, on_error)

    def owner_device(device=Depends(binding)):
        if life_binding is not None and device != life_binding:
            raise HTTPException(403)
        return device

    def features(device):
        return {**({"gateway_pipeline": True} if services and services.gateway_managed else {}),
                "profile": True, "quote_v2": True, "assistant_quote": True, "tool_activity": True,
                "tool_details": bool(services and device == life_binding),
                "ask_user": bool(services and services.ask_user), "transcribe": asr is not None}

    @app.get("/v1/bootstrap")
    def bootstrap(response: Response, device=Depends(binding)):
        response.headers["Cache-Control"] = "no-store"
        return {"server_version": SERVER_VERSION, "features": features(device), "profile": store.profile(),
                "transcribe": ({"formats": asr.formats, "max_bytes": audio.MAX_BYTES,
                                "max_duration_ms": audio.MAX_MS} if asr else None)}

    recording = asyncio.Lock()

    @app.post("/v1/transcribe")
    async def transcribe(request: Request, response: Response, _=Depends(owner_device)):
        if asr is None:
            raise ApiError(503, "asr_unavailable")
        kind = audio.canonical(media_type(request))
        if kind not in asr.formats:
            raise ApiError(415, "unsupported_audio_format")
        if recording.locked():
            raise ApiError(429, "asr_busy", True)
        async with recording:
            try:
                raw = await asyncio.wait_for(read_body(request, audio.MAX_BYTES, "audio_too_large"), 30)
                duration = audio.probe(raw, kind)
                response.headers["Cache-Control"] = "no-store"
                return await voice.transcribe(app.state.runtime, asr, raw, kind, duration)
            except audio.InvalidAudio as exc:
                raise ApiError(422, exc.code) from None
            except (asyncio.TimeoutError, voice.Timeout):
                raise ApiError(504, "asr_timeout", True) from None
            except voice.Failed:
                raise ApiError(502, "asr_failed", True) from None

    @app.get("/v1/profile")
    def read_profile(response: Response, _=Depends(binding)):
        response.headers["Cache-Control"] = "no-store"
        return store.profile()

    def profile_changed(result, changed=True):
        runtime = app.state.runtime
        if changed:
            runtime.profile_revision = result["revision"]
            runtime.notify()
        return result

    @app.put("/v1/profile")
    async def write_profile(body: profile.Update, _=Depends(owner_device)):
        before = store.profile()["revision"]
        result = await app.state.runtime.write(store.update_profile, body)
        return profile_changed(result, result["revision"] != before)

    @app.put("/v1/profile/{role}/avatar")
    async def upload_avatar(role: Literal["assistant", "user"], request: Request, _=Depends(owner_device)):
        mime = media_type(request)
        if mime not in profile.IMAGE_TYPES:
            raise ApiError(415, "unsupported_image_type")
        raw = await read_body(request, profile.MAX_UPLOAD, "image_too_large")
        jpeg, size = await asyncio.to_thread(profile.normalize_avatar, raw, mime)
        result, changed = await app.state.runtime.write(store.set_avatar, role, jpeg, size)
        return profile_changed(result, changed)

    @app.delete("/v1/profile/{role}/avatar")
    async def delete_avatar(role: Literal["assistant", "user"], _=Depends(owner_device)):
        result, changed = await app.state.runtime.write(store.set_avatar, role)
        return profile_changed(result, changed)

    @app.get("/v1/profile/{role}/avatar")
    def read_avatar(role: Literal["assistant", "user"], request: Request, _=Depends(binding)):
        item = store.avatar(role)
        if item is None:
            raise NotFound
        data, version = item
        tag = f'"a{version}"'
        headers = {"ETag": tag, "Cache-Control": "private, max-age=31536000, immutable"}
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type="image/jpeg", headers=headers)

    @app.post("/v1/asks/{ask_id}/dismiss")
    async def dismiss_ask(ask_id: str, _=Depends(owner_device)):
        if len(ask_id) != 32 or any(c not in "0123456789abcdef" for c in ask_id):
            raise NotFound
        runtime = app.state.runtime
        result = await runtime.write(store.dismiss_ask, ask_id)
        runtime.notify()
        return result

    @app.post("/v1/messages")
    async def submit(request: Request, response: Response, device: str = Depends(binding)):
        # Bound even chunked uploads before JSON parsing or image decoding.
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 384 * 1024:
                raise HTTPException(413)
            raw.extend(chunk)
        try:
            message = await asyncio.to_thread(Message.model_validate_json, raw)
        except ValueError:
            raise RequestValidationError([]) from None
        if message.client_message_id.startswith(("telegram:", "qq:", "wechat:")):
            raise RequestValidationError([])
        options = {"quote": message.quote} if "quote" in message.model_fields_set or not message.replace else {}
        if message.ask_answer:
            options["ask_answer"] = message.ask_answer
        receipt, created = await app.state.runtime.submit(
            device, message.client_message_id, message.content, message.reply_to, message.attachment, message.replace,
            **options
        )
        if created:
            response.status_code = 202
        return receipt

    @app.get("/v1/turns/{turn_id}/attachment")
    def attachment(turn_id: str, _=Depends(binding)):
        import base64
        item = store.attachment(turn_id)
        item["data"] = base64.b64encode(item["data"]).decode("ascii")
        return JSONResponse(item, headers={"Cache-Control": "no-store"})

    @app.post("/v1/messages/search")
    def search(body: Search, _=Depends(binding)):
        if not body.q.strip():
            raise HTTPException(422)
        return JSONResponse(store.search(body.q.strip(), body.before_seq, 30), headers={"Cache-Control": "no-store"})

    @app.get("/v1/messages")
    def snapshot(before_seq: int | None = Query(None, ge=1, le=MAX_SEQ),
                 limit: int = Query(40, ge=1, le=100), _=Depends(binding)):
        return store.snapshot(before_seq, limit)

    @app.get("/v1/usage/latest")
    def latest_usage(response: Response, low: int | None = Query(None, ge=0, le=MAX_SEQ),
                     high: int | None = Query(None, ge=0, le=MAX_SEQ), _=Depends(binding)):
        if (low is None) != (high is None) or (low is not None and low > high):
            raise InvalidRange
        response.headers["Cache-Control"] = "no-store"
        sample = store.latest_usage()
        if sample and low is not None:
            total = sample["input"]
            sample["range_status"] = "low" if total < low else "high" if total > high else "normal"
        return {"latest": sample}

    @app.get("/v1/turns/{turn_id}")
    def turn(turn_id: str, _=Depends(binding)):
        return store.turn(turn_id)

    @app.post("/v1/turns/{turn_id}/cancel")
    async def cancel(turn_id: str, attempt_id: str | None = None, _=Depends(binding)):
        runtime = app.state.runtime
        result = await runtime.write(store.cancel, turn_id, attempt_id)
        if result["state"] == "cancelled" or result["regeneration"] == "cancelled":
            runtime.cancel_active(turn_id, result["attempt_id"])
            runtime.export_ready.set()
            runtime.notify()
        return result

    @app.post("/v1/turns/{turn_id}/regenerate")
    async def regenerate(turn_id: str, body: Regenerate, response: Response, device=Depends(binding)):
        runtime = app.state.runtime
        result, created = await runtime.write(
            store.regenerate, turn_id, device, body.request_id, body.version
        )
        if created:
            runtime.work.set()
            runtime.notify()
            response.status_code = 202
        return result

    @app.get("/v1/turns/{turn_id}/answers")
    def answers(turn_id: str, _=Depends(binding)):
        return store.answers(turn_id)

    @app.post("/v1/turns/{turn_id}/select")
    async def select(turn_id: str, body: SelectAnswer, _=Depends(binding)):
        runtime = app.state.runtime
        runtime.last_recall = None
        result = await runtime.write(
            store.select_answer, turn_id, body.version, body.target_version,
            services.export_delay if services else None,
        )
        runtime.export_ready.set()
        runtime.notify()
        return result

    @app.delete("/v1/turns/{turn_id}")
    async def delete_turn(turn_id: str, version: int = Query(ge=1, le=MAX_SEQ), _=Depends(binding)):
        runtime = app.state.runtime
        runtime.last_recall = None
        result = await runtime.write(store.delete_turn, turn_id, version)
        runtime.export_ready.set()
        runtime.notify()
        return result

    if services and services.approval_binding:
        def approver(device=Depends(binding)):
            if device != services.approval_binding:
                raise HTTPException(403)

        @app.get("/v1/turns/{turn_id}/approval")
        async def proposal(turn_id: str, response: Response, _=Depends(approver)):
            response.headers["Cache-Control"] = "no-store"
            return {"pending": app.state.runtime.proposal(turn_id)}

        @app.post("/v1/turns/{turn_id}/approval")
        async def decide(turn_id: str, decision: Decision, _=Depends(approver)):
            if not app.state.runtime.decide(turn_id, decision.approval_id, decision.approve):
                raise HTTPException(409)
            return {"received": True}

    if services:
        @app.get("/v1/memory")
        def memory_status(_=Depends(binding)):
            return store.memory_status()

        @app.get("/v1/memory/review")
        def review(before_seq: int | None = Query(None, ge=1, le=MAX_SEQ),
                   limit: int = Query(40, ge=1, le=100), _=Depends(binding)):
            return store.review_exports(before_seq, limit)

        @app.put("/v1/memory")
        async def set_memory(setting: MemorySetting, device=Depends(binding)):
            runtime = app.state.runtime
            if life_binding and device != life_binding:
                raise HTTPException(403)
            result = await runtime.write(store.memory_status, setting.paused)
            if setting.paused:
                runtime.last_recall = None
            runtime.export_ready.set()
            return result

        @app.get("/v1/turns/{turn_id}/activity")
        def activity(turn_id: str, _=Depends(binding)):
            return store.activity(turn_id)

        @app.post("/v1/turns/{turn_id}/memory/skip")
        async def skip_memory(turn_id: str, device=Depends(binding)):
            if life_binding and device != life_binding:
                raise HTTPException(403)
            if services.gateway_managed:
                raise ApiError(409, "archive_managed_by_gateway")
            # If already claimed, report the actual state with no promise of recall.
            changed = await app.state.runtime.write(store.skip_export, turn_id)
            activity = await asyncio.to_thread(store.activity, turn_id)
            return {"withdrawn": changed, **activity}

    if life_binding is not None:
        def owner(response: Response, device=Depends(binding)):
            if device != life_binding:
                raise HTTPException(403)
            response.headers["Cache-Control"] = "no-store"

        if owner_reads is not None:
            app.include_router(owner_reads, prefix="/v1", dependencies=[Depends(owner)])

        @app.get("/v1/turns/{turn_id}/tools/{tool_id}")
        async def tool_detail(turn_id: str, tool_id: int, _=Depends(owner)):
            if not services or not 1 <= tool_id <= MAX_SEQ:
                raise NotFound
            # Serialize reads with answer selection, erasure and tool receipts.
            return await app.state.runtime.write(store.tool_detail, turn_id, tool_id)

        @app.get("/v1/controls")
        def preferences(_=Depends(owner)):
            return controls.view(store, services)

        @app.put("/v1/controls")
        async def update_controls(body: controls.Update, _=Depends(owner)):
            try:
                return await app.state.runtime.write(controls.view, store, services, body)
            except ValueError:
                raise HTTPException(422) from None

        @app.get("/v1/controls/cache")
        def cache(_=Depends(owner)):
            return controls.recent_cache(store)

        @app.get("/v1/controls/tools")
        async def catalog(_=Depends(owner)):
            configured = services.configured_tools if services else ()
            allowed = await asyncio.to_thread(store.permitted_tools, configured)
            online = []
            if configured:
                try:
                    async with asyncio.timeout(3):
                        online = await services.gateway.available_tools(services.tools)
                except TimeoutError:
                    pass
            online = [*online, *([tools.ASK] if tools.ASK in configured else [])]
            return {"tools": [dict(name=name, enabled=name in allowed, available=name in online,
                                   risk=tools.risk(name)) for name in configured],
                    "approval": bool(services and services.approval_binding==life_binding)}

        @app.get("/v1/controls/recall")
        async def recall(_=Depends(owner)):
            runtime = app.state.runtime
            item = runtime.last_recall
            if item:
                turn_id, attempt, text = item
                turn = await asyncio.to_thread(store.turn, turn_id)
                paused = (await asyncio.to_thread(store.memory_status))["paused"]
                if (runtime.last_recall is item and not paused and not turn["memory_disabled"]
                        and turn["state"] == "completed" and turn["attempt_id"] == attempt
                        and turn["regeneration"] in (None, "completed")):
                    return {"turn_id": turn_id, "text": text}
            return {}

        if health is not None:
            @app.get("/v1/life/health/huawei")
            async def health_summary(_=Depends(owner)):
                try:
                    async with asyncio.timeout(22):
                        return await health.read()
                except Exception:
                    raise HTTPException(502,"Health data unavailable") from None

        @app.get("/v1/life/alerts")
        async def phone_alerts(after: int = Query(0, ge=0, le=MAX_SEQ),
                               wait: int = Query(0, ge=0, le=20), _=Depends(owner)):
            if not wait:
                return await asyncio.to_thread(delivery.alerts, store)
            runtime = app.state.runtime
            deadline = asyncio.get_running_loop().time() + wait
            while True:
                signal = runtime.changed
                result = await asyncio.to_thread(delivery.alerts, store)
                if result["latest"] and result["latest"]["seq"] > after:
                    return dict(result, wait_supported=True)
                try:
                    await asyncio.wait_for(signal.wait(),deadline-asyncio.get_running_loop().time())
                except TimeoutError:
                    return {"latest": None, "wait_supported": True}

        @app.get("/v1/life/channels")
        def contact_channels(_=Depends(owner)):
            adapters = store.life.adapters
            return {"dry_run": store.life.settings()["dry_run"], "delivery": list(store.life.routes),
                    "bound": list(adapters.endpoints), "available": adapters.available(),
                    "sources": list(adapters.readers), "models": list(store.life.review_models),
                    "draft_models": list(store.life.draft_models)}

        @app.get("/v1/life/initiative")
        def previews(_=Depends(owner)):
            return initiative.list_items(store.life)

        @app.delete("/v1/life/plans/{plan_id}")
        async def cancel_plan(plan_id: int, _=Depends(owner)):
            if not 0 < plan_id <= MAX_SEQ:
                raise HTTPException(422)
            result = await app.state.runtime.write(initiative.cancel, store.life, plan_id)
            app.state.life_changed.set()
            return result

        @app.get("/v1/life/models")
        def mood_models(_=Depends(owner)):
            return {"models": list(store.life.models), "chat_model": services.model_ref if services else None}

        @app.get("/v1/life/mood/history")
        def mood_history(limit: int = Query(40, ge=1, le=200), _=Depends(owner)):
            return store.life.mood(limit)

        @app.get("/v1/life/settings")
        def life_settings(_=Depends(owner)):
            return store.life.settings()

        @app.put("/v1/life/settings")
        async def configure_life(body: SettingsUpdate, _=Depends(owner)):
            try:
                return await app.state.runtime.write(store.life.settings, body)
            finally:
                app.state.life_changed.set()

        @app.get("/v1/life/mood")
        def mood(_=Depends(owner)):
            return store.life.mood()

        @app.get("/v1/life/checks")
        def checks(before: int = Query(MAX_SEQ, ge=1, le=MAX_SEQ),
                   limit: int = Query(40, ge=1, le=100), _=Depends(owner)):
            return store.life.checks(limit, before)

    @app.get("/v1/events")
    async def events(after: int = Query(0, ge=0, le=MAX_SEQ),
                     last_event_id: int | None = Header(None, ge=0, le=MAX_SEQ),
                     follow: bool = True, _=Depends(binding)):
        cursor = after if last_event_id is None else last_event_id
        runtime = app.state.runtime
        signal = runtime.changed
        first = await asyncio.to_thread(store.event_page, cursor)
        return StreamingResponse(
            stream(runtime, cursor, first, signal, follow),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return app
