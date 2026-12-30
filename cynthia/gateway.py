"""Internal inference protocol. The caller owns the isolated HTTPX client."""

import re
from collections.abc import AsyncIterator
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .tools import SCHEMAS, Audit, Result, ToolCall, ToolRequest, revision, risk

_TOOLS = "/internal/v1/tool-calls"
_PATH = "/internal/v1/inferences"
_MAX_FRAME = 256 * 1024
_MAX_STREAM = 2 * 1024 * 1024
_Count = Annotated[int, Field(ge=0, le=2**63 - 1)]


class GatewayError(RuntimeError):
    """No final answer can be committed. The attempt may still be billable."""


class ToolDenied(GatewayError):
    def __init__(self, audit):
        super().__init__("Tool denied")
        self.audit = audit


class Incomplete(GatewayError):
    def __init__(self, receipt):
        super().__init__("Not a final answer")
        self.receipt = receipt


TOTALS = ("input", "cache_read", "cache_write", "output", "amount_micros")


class Charge(BaseModel):
    model_config = ConfigDict(strict=True)

    attempt_id: str
    stop: Literal["end_turn", "cancelled", "failed", "max_tokens", "tool_use"]
    model: str = Field(min_length=1, max_length=256, pattern=r"\S")
    upstream: str | None = Field(default=None, min_length=1, max_length=128)
    input: _Count
    cache_read: _Count
    cache_write: _Count
    output: _Count
    amount_micros: _Count
    unit: Literal["CNY", "credits"]
    billing: Literal["settled"]


class Receipt(Charge):
    thinking_summary: str | None = Field(default=None, max_length=2048)
    charges: list[Charge] | None = Field(default=None, min_length=1, max_length=3)

    @model_validator(mode="after")
    def consistent_charges(self):
        rows = self.charges
        if rows is None:
            return self
        if (len({_attempt(c.attempt_id) for c in rows} | {self.attempt_id}) != len(rows) + 1
                or any(c.unit != self.unit or not c.upstream for c in rows)
                or any(c.stop != "failed" for c in rows[:-1])
                or any(getattr(rows[-1], k) != getattr(self, k) for k in ("model", "upstream", "stop"))
                or any(sum(getattr(c, k) for c in rows) != getattr(self, k) for k in TOTALS)):
            raise ValueError("Inconsistent upstream breakdown")
        return self


class _Delta(BaseModel):
    model_config = ConfigDict(strict=True)

    text: str
    attempt_id: str | None = None


def _attempt(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise GatewayError("Invalid attempt ID")
    return value


def _receipt(data: bytes, attempt_id: str) -> dict:
    result = Receipt.model_validate_json(data)
    if result.attempt_id != attempt_id:
        raise GatewayError("Mismatched inference receipt")
    return result.model_dump(exclude_none=True)


async def _events(response: httpx.Response) -> AsyncIterator[tuple[bytes, bytes]]:
    """Frame SSE before decoding JSON, including fragmented UTF-8 and CRLF."""
    buffer = b""
    event = b""
    data = []
    size = 0
    total = 0
    previous_cr = False
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > _MAX_STREAM:
            raise GatewayError("Oversized inference stream")
        # A bare CR ends a line. Ignore a following LF in the next packet.
        if previous_cr:
            chunk = chunk.removeprefix(b"\n")
        previous_cr = chunk.endswith(b"\r")
        lines = (buffer + chunk).splitlines(keepends=True)
        buffer = b""
        if lines and not lines[-1].endswith((b"\n", b"\r")):
            buffer = lines.pop()
        for line in lines:
            size += len(line)
            if size > _MAX_FRAME:
                raise GatewayError("Oversized event")
            line = line.rstrip(b"\r\n")
            if not line:
                if event or data:
                    yield event, b"\n".join(data)
                event, data, size = b"", [], 0
                continue
            field, _, value = line.partition(b":")
            if field == b"event":
                event = value.removeprefix(b" ")
            elif field == b"data":
                data.append(value.removeprefix(b" "))
        if size + len(buffer) > _MAX_FRAME:
            raise GatewayError("Oversized event")


class Gateway:
    def __init__(self, client: httpx.AsyncClient, *, approval_token=None):
        self.client = client
        self.approval_token = approval_token

    async def infer(self, payload: dict) -> AsyncIterator[str | dict | ToolRequest]:
        """Only a matching end_turn receipt makes the provisional text final."""
        attempt_id = _attempt(payload.get("attempt_id"))
        tool = None
        try:
            async with self.client.stream(
                "POST", _PATH, json=payload, headers={"Accept": "text/event-stream", **({"X-CCR-Media": "jpeg"} if any(
                    b.get("type") == "image" for m in payload.get("messages", []) for b in m["content"]) else {})},
                follow_redirects=False,
            ) as response:
                media = response.headers.get("content-type", "").partition(";")[0]
                if response.status_code != 200 or media.lower().strip() != "text/event-stream":
                    raise GatewayError("Expected inference stream")
                async for event, data in _events(response):
                    if event == b"text.delta" and tool is None:
                        delta = _Delta.model_validate_json(data)
                        if delta.attempt_id is not None and delta.attempt_id != attempt_id:
                            raise GatewayError("Mismatched inference delta")
                        yield delta.text
                    elif event == b"tool.request" and tool is None:
                        tool = ToolRequest.model_validate_json(data)
                        if (tool.attempt_id != attempt_id or payload.get("purpose") != "chat"
                                or tool.name not in payload.get("tool_names", [])):
                            raise GatewayError("Unauthorized tool request")
                    elif event == b"inference.completed":
                        receipt = _receipt(data, attempt_id)
                        if receipt["stop"] != ("tool_use" if tool else "end_turn"):
                            raise Incomplete(receipt)
                        break
                    else:
                        raise GatewayError("Failed or unsupported inference event")
                else:
                    raise GatewayError("Incomplete inference stream")
        except (httpx.HTTPError, ValueError, TypeError):
            raise GatewayError("Invalid inference response or transport failure") from None
        if tool:
            yield tool
        yield receipt

    async def available_tools(self, selected):
        """Only expose the intersection of locally selected and currently granted reads."""
        try:
            response = await self.client.get("/internal/v1/tools", params={"purpose": "chat"},
                                             follow_redirects=False)
            if response.status_code != 200 or len(response.content) > 32768:
                return []
            catalog = response.json()
            if catalog["toolset_revision"] != revision([t["name"] for t in catalog["tools"]]):
                return []
            return sorted({t["name"] for t in catalog["tools"]
                           if t["name"] in selected and t["risk"] == risk(t["name"])
                           and t["input_schema"] == SCHEMAS[t["name"]].model_json_schema()})
        except (ValueError, TypeError, KeyError, httpx.HTTPError):
            return []

    async def approve(self, call: ToolCall):
        if not self.approval_token or not call.approval_id:
            raise GatewayError("Approvals disabled")
        response = await self.client.post(
            "/internal/v1/approvals", json=call.model_dump(), follow_redirects=False,
            headers={"Authorization": f"Bearer {self.approval_token}"},
        )
        if response.status_code != 204:
            raise GatewayError("Approval unavailable")

    async def call_tool(self, call: ToolCall) -> Result:
        try:
            async with self.client.stream("POST", _TOOLS, json=call.model_dump(),
                                          follow_redirects=False) as response:
                if response.status_code not in (200, 403):
                    raise GatewayError("Tool unavailable")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > 32768:
                        raise GatewayError("Tool response too large")
                    data.extend(chunk)
                if response.status_code == 403:
                    audit = Audit.model_validate_json(data)
                    if audit.action_key != call.action_key or audit.status != "failed":
                        raise GatewayError("Mismatched denial")
                    raise ToolDenied(audit)
                result = Result.model_validate_json(data)
                if result.action_key != call.action_key:
                    raise GatewayError("Mismatched tool result")
                return result
        except (ValueError, httpx.HTTPError):
            raise GatewayError("Invalid tool response or transport failure") from None

    async def lookup_tool(self, action_key: str) -> Audit | None:
        try:
            response = await self.client.get(f"{_TOOLS}/{_attempt(action_key)}",
                                             follow_redirects=False)
            if response.status_code in (202, 404):
                return None
            if response.status_code != 200:
                raise GatewayError("Tool lookup failed")
            audit = Audit.model_validate_json(response.content)
            if audit.action_key != action_key:
                raise GatewayError("Mismatched audit")
            return audit
        except (ValueError, httpx.HTTPError):
            raise GatewayError("Invalid audit or transport failure") from None

    async def lookup(self, attempt_id: str) -> dict | None:
        path = f"{_PATH}/{_attempt(attempt_id)}"
        try:
            response = await self.client.get(path, follow_redirects=False)
            if response.status_code in (202, 404):
                return None
            if response.status_code != 200:
                raise GatewayError("Receipt lookup failed")
            return _receipt(response.content, attempt_id)
        except (httpx.HTTPError, ValueError, TypeError):
            raise GatewayError("Invalid receipt or transport failure") from None
