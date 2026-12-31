"""Private ASGI service for synthetic upstream and read-only integration tests."""

import asyncio
import json
import secrets
import time
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import Field

from cynthia.gateway import Receipt
from cynthia.tools import ASK, Identifier, NAMES, NOTE, SCHEMAS, Result, Strict, ToolCall, ToolRequest, revision, risk
from .ledger import Ledger
from .mcp import ReadDenied
from .providers import StreamProvider


class Text(Strict):
    type: Literal["text"]
    text: str = Field(min_length=1)


class ImageSource(Strict):
    type: Literal["base64"]
    media_type: Literal["image/jpeg"]
    data: str = Field(min_length=1, max_length=174764, pattern=r"^[a-zA-Z0-9+/]+={0,2}$")


class Image(Strict):
    type: Literal["image"]
    source: ImageSource


class Use(Strict):
    type: Literal["tool_use"]
    id: Identifier
    name: str
    input: dict[str, str | list[str]]


class Output(Strict):
    type: Literal["tool_result"]
    tool_use_id: Identifier
    content: str


class Message(Strict):
    role: Literal["user", "assistant"]
    content: list[Text | Use | Output | Image] = Field(min_length=1)


class Inference(Strict):
    run_id: Identifier
    attempt_id: Identifier
    purpose: Literal["chat", "summary", "mood", "outreach", "draft"]
    model_ref: str
    policy_version: int
    system: list[Text] = Field(min_length=1)
    messages: list[Message] = Field(min_length=1, max_length=64)
    toolset_revision: str
    tool_names: list[str]
    max_output_tokens: int = Field(gt=0)
    stream: bool

    def check(self, models, tools):
        if self.model_ref not in models.get(self.purpose, ()):
            raise HTTPException(403)
        if self.policy_version != 1 or not self.stream:
            raise HTTPException(409)
        if self.toolset_revision != revision(self.tool_names):
            raise HTTPException(409)
        # Core answers its own question card; it is never part of the Gateway catalog.
        if self.tool_names and (self.purpose != "chat" or not set(self.tool_names) - {ASK} <= tools
                                or self.tool_names != sorted(set(self.tool_names))):
            raise HTTPException(403)
        if self.max_output_tokens > {"chat": 2048, "summary": 768, "mood": 384, "outreach": 160, "draft": 256}[self.purpose]:
            raise HTTPException(422)
        if len(self.messages) % 2 != 1:
            raise HTTPException(422)
        steps = 0
        for i, message in enumerate(self.messages):
            if message.role != ("user", "assistant")[i % 2]:
                raise HTTPException(422)
            for block in message.content:
                if isinstance(block, Output):
                    steps += 1
        # Every non-text block in a continuation is checked against the prior
        # grant and result in Ledger.admit, including the original frozen prefix.
        images = [i for i,m in enumerate(self.messages) for b in m.content if isinstance(b, Image)]
        if images and (self.purpose != "chat" or images != [len(self.messages)-1-2*steps]):
            raise HTTPException(422)
        if not steps and any(not isinstance(b, (Text, Image)) for m in self.messages for b in m.content):
            raise HTTPException(422)
        return steps


class Reply(Strict):
    receipt: Receipt
    thinking_summary: str | None = Field(default=None, max_length=2048)
    text: str = Field(default="", max_length=32768)
    tool: ToolRequest | None = None


def frame(name, data):
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def status(receipt):
    return JSONResponse(receipt) if receipt else Response(status_code=202)


def create_gateway(path, *, token, models, infer, readers=None, mcp=None, summary_pool=None,
                   approval_token=None, mood_providers=None, outreach_providers=None, draft_providers=None):
    """No environment defaults. The caller provides all synthetic adapters explicitly."""
    if not token or not token.isascii() or token.strip() != token:
        raise ValueError("Missing internal token")
    if approval_token is not None and (
        not approval_token or approval_token == token or not approval_token.isascii()
        or approval_token.strip() != approval_token or mcp is not None
    ):
        raise ValueError("Sandbox notes require isolated approval credentials and no MCP")
    if mcp is not None and readers:
        raise ValueError("Choose a single tool registry")
    readers = dict(readers or {})

    async def available():
        return await mcp.available() if mcp is not None else set(readers) | ({NOTE} if approval_token else set())

    if not readers.keys() <= set(NAMES):
        raise ValueError("Only the two read-only fixtures are supported")
    models = {purpose: frozenset(names) for purpose, names in models.items()}
    routes = {"mood": dict(mood_providers or {}), "outreach": dict(outreach_providers or {}),
              "draft": dict(draft_providers or {})}
    for purpose, providers in routes.items():
        if (providers.keys() != models.get(purpose, frozenset())
                or not all(callable(provider) for provider in providers.values())):
            raise ValueError(f"Every {purpose} model needs an explicit provider")
    ledger = Ledger(path)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    def authenticate(request, credential=token):
        expected = ("Bearer " + credential).encode()
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), expected):
            raise HTTPException(401)

    async def parse(request, schema, limit, credential=token):
        authenticate(request, credential)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413)
            data.extend(chunk)
        try:
            return schema.model_validate_json(data)
        except ValueError:
            raise HTTPException(422) from None

    @app.get("/internal/v1/inferences/{attempt}")
    async def lookup(request: Request, attempt: str):
        authenticate(request)
        return status(await asyncio.to_thread(ledger.lookup, attempt))

    @app.get("/internal/v1/inferences/{attempt}/dispatches")
    async def physical_charges(request: Request, attempt: str):
        authenticate(request)
        await asyncio.to_thread(ledger.lookup, attempt)
        return {"dispatches": await asyncio.to_thread(ledger.dispatches, attempt)}

    @app.post("/internal/v1/inferences")
    async def inference(request: Request):
        body = await parse(request, Inference, (512 if request.headers.get("X-CCR-Media") == "jpeg" else 256) * 1024)
        step = body.check(models, await available() if body.tool_names else set())
        payload = body.model_dump()
        try:
            epochs = mcp.epochs([n for n in body.tool_names if n != ASK]) if mcp is not None else {}
        except ReadDenied:
            raise HTTPException(403) from None
        prior = await asyncio.to_thread(ledger.admit, payload, step, epochs)
        if prior:
            return status(prior if "billing" in prior else None)
        pooled = (summary_pool is not None and body.purpose == "summary"
                  and body.model_ref == summary_pool.model_ref)
        provider = routes[body.purpose][body.model_ref] if body.purpose in routes else infer
        if not pooled and isinstance(provider, StreamProvider):
            return StreamingResponse(forward(provider, body, payload), media_type="text/event-stream")
        try:
            async with asyncio.timeout(55):
                raw = await summary_pool.run(ledger, payload) if pooled else await provider(body.model_dump())
        except Exception:
            raise HTTPException(502) from None
        wire = await finalize(body, payload, raw, streamed=False)
        return Response(wire, media_type="text/event-stream")

    async def forward(provider, body, payload):
        try:
            async with asyncio.timeout(55):
                async for item in provider.stream(payload):
                    if isinstance(item, str):
                        yield frame("text.delta", {"attempt_id": body.attempt_id, "text": item})
                    else:
                        yield await finalize(body, payload, item, streamed=True)
                        return
        except Exception:
            # No retries or partial tool proposals. The attempt remains queryable.
            yield frame("inference.failed", {"attempt_id": body.attempt_id})

    async def finalize(body, payload, raw, *, streamed):
        try:
            receipt = Receipt.model_validate(raw["receipt"]).model_dump(exclude_none=True)
            if receipt["attempt_id"] != body.attempt_id:
                raise ValueError("Mismatched receipt")
        except Exception:
            raise HTTPException(502) from None
        try:
            reply = Reply.model_validate(raw)
            tool, text = reply.tool, reply.text
            if ((receipt["stop"] == "tool_use") != bool(tool)
                    or tool and (tool.name not in body.tool_names or tool.attempt_id != body.attempt_id)):
                raise ValueError("Unapproved model action")
        except ValueError:
            # Rejection of a malformed tool proposal does not erase provider usage.
            if not receipt.get("charges"):
                receipt["stop"] = "failed"
            # Keep the precise stop code of a billed pool dispatch. Without a
            # matching tool frame or usable text Core will discard this summary.
            tool, text = None, ""
        await asyncio.to_thread(ledger.settle, payload, receipt, text, tool)
        wire = ""
        if text and not streamed:
            wire += frame("text.delta", {"attempt_id": body.attempt_id, "text": text})
        if tool:
            wire += frame("tool.request", tool.model_dump())
        if body.purpose == "chat" and receipt["stop"] == "end_turn" and text and reply.thinking_summary:
            receipt["thinking_summary"] = reply.thinking_summary
        wire += frame("inference.completed", receipt)
        return wire

    @app.get("/internal/v1/tools")
    async def catalog(request: Request, purpose: str = ""):
        authenticate(request)
        if purpose != "chat" or not models.get("chat"):
            raise HTTPException(403)
        names = await available()
        return {"toolset_revision": revision(names), "tools": [
            {"name": name, "risk": risk(name), "input_schema": SCHEMAS[name].model_json_schema()}
            for name in sorted(names)
        ]}

    @app.get("/internal/v1/tool-calls/{action_key}")
    async def audit(request: Request, action_key: str):
        authenticate(request)
        return status(await asyncio.to_thread(ledger.lookup, action_key, action=True))

    if approval_token:
        @app.post("/internal/v1/approvals")
        async def approve(request: Request):
            call = await parse(request, ToolCall, 8192, credential=approval_token)
            await asyncio.to_thread(ledger.approve, call)
            return Response(status_code=204)

    @app.post("/internal/v1/tool-calls")
    async def invoke(request: Request):
        call = await parse(request, ToolCall, 8192)
        if (mcp is None and call.name not in await available()) or not models.get("chat"):
            raise HTTPException(403)
        audit = {"action_key": call.action_key, "audit_id": uuid4().hex, "status": "completed"}
        note = Result(**audit, result="已写入模拟笔记本。") if call.name == NOTE else None
        prior = await asyncio.to_thread(ledger.claim, call, note)
        if prior:
            return status(prior if "audit_id" in prior else None)
        if note:
            return note.model_dump()
        try:
            remaining = min(5, call.deadline - time.time())
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                epoch = await asyncio.to_thread(ledger.epoch, call)
                if mcp is not None:
                    value = await mcp.invoke(call, audit["audit_id"], epoch)
                elif epoch is not None:
                    raise ReadDenied
                else:
                    value = await readers[call.name](dict(call.args))
            result = Result(**audit, result=value)
        except ReadDenied:
            denied = {**audit, "status": "failed"}
            await asyncio.to_thread(ledger.finish, call, denied)
            return JSONResponse(denied, status_code=403)
        except Exception:
            if mcp is not None:
                # An RPC may have reached the server. No replay or invented failure receipt.
                return Response(status_code=202)
            await asyncio.to_thread(ledger.finish, call, {**audit, "status": "failed"})
            raise HTTPException(502) from None
        await asyncio.to_thread(ledger.finish, call, audit, result.result)
        return result.model_dump()

    return app
