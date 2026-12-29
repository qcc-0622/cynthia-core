"""Ombre Brain transport. The caller owns client credentials and network isolation."""

import asyncio
import json
import re
from contextlib import suppress

import httpx


_MAX_CHARS = 4000
_LEGACY_SESSION_CHARS = 4000
_MAX_BODY = 256 * 1024


class OmbreError(Exception):
    """Protocol error without remote payloads or private memory content."""


async def _rpc_result(response: httpx.Response, request_id: int) -> dict:
    """Stop at the matching response, even if the SSE connection stays open."""
    response.raise_for_status()
    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
    is_sse = mime == "text/event-stream"
    parts = []
    size = 0
    async for line in response.aiter_lines():
        size += len(line) + 1
        if size > _MAX_BODY:
            raise OmbreError("Oversized MCP response")
        if not is_sse:
            parts.append(line)
        elif line.startswith("data:"):
            parts.append(line[5:].lstrip(" "))
        elif not line and parts:
            packet = json.loads("\n".join(parts))
            parts.clear()
            if isinstance(packet, dict) and packet.get("id") == request_id:
                break
    else:
        if not parts:
            raise OmbreError("Missing MCP result")
        packet = json.loads("\n".join(parts))

    if (not isinstance(packet, dict) or packet.get("jsonrpc") != "2.0"
            or packet.get("id") != request_id or "error" in packet
            or not isinstance(packet.get("result"), dict)):
        raise OmbreError("Invalid MCP result")
    return packet["result"]


class Ombre:
    def __init__(self, client: httpx.AsyncClient, *, receipts: httpx.AsyncClient | None = None):
        self.client = client
        self.receipts = receipts

    async def recall(self, query: str) -> str:
        # Empty breath queries surface unrelated buckets. Never issue one.
        if not query.strip():
            return ""
        headers = {"Accept": "application/json, text/event-stream"}
        init = {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "cynthia-core", "version": "0.2"}},
        }
        try:
            async with self.client.stream("POST", "/mcp", headers=headers, json=init,
                                          follow_redirects=False) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    headers["Mcp-Session-Id"] = session
                info = await _rpc_result(response, 1)
            version = info.get("protocolVersion")
            if version not in ("2025-03-26", "2025-06-18", "2025-11-25"):
                raise OmbreError("Unsupported MCP protocol")
            headers["MCP-Protocol-Version"] = version
            ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            response = await self.client.post("/mcp", headers=headers, json=ready,
                                              follow_redirects=False)
            response.raise_for_status()
            call = {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "breath", "arguments": {
                    "query": query.strip()[:_MAX_CHARS], "max_results": 5, "max_tokens": 1500,
                }},
            }
            async with self.client.stream("POST", "/mcp", headers=headers, json=call,
                                          follow_redirects=False) as response:
                result = await _rpc_result(response, 2)
            blocks = result.get("content")
            if result.get("isError") or not isinstance(blocks, list):
                raise OmbreError("MCP breath failed")
            texts = [b["text"] for b in blocks if isinstance(b, dict)
                     and b.get("type") == "text" and isinstance(b.get("text"), str)]
            if blocks and not texts:
                raise OmbreError("Missing breath text")
            text = "\n".join(texts).strip()
            # Some lookup errors are returned as plain FastMCP text blocks.
            if text in ("检索过程出错，请稍后重试。", "读取 feel 失败。") or text.startswith("记忆系统暂时无法访问"):
                raise OmbreError("Memory lookup unavailable")
            return "" if text == "未找到相关记忆。" else text[:_MAX_CHARS]
        finally:
            if "Mcp-Session-Id" in headers:
                # Stateful FastMCP sessions are local to this recall only.
                with suppress(httpx.HTTPError, TimeoutError):
                    async with asyncio.timeout(1):
                        await self.client.delete("/mcp", headers=headers, follow_redirects=False)

    async def _receipt(self, key: str, text: str | None = None) -> str:
        if self.receipts is None or not re.fullmatch("[a-f0-9]{32}", key):
            return "unknown"
        path = f"/internal/v1/exports/{key}"
        try:
            if text is None:
                response = await self.receipts.get(path, follow_redirects=False)
            else:
                response = await self.receipts.post(path, json={"session_text": text},
                                                    follow_redirects=False)
                if response.status_code in (400, 401, 403, 409, 413):
                    return "failed"
            if response.status_code == 200:
                result = response.json()
                if (isinstance(result, dict) and set(result) == {"fingerprint", "state"}
                        and result["fingerprint"] == key
                        and result["state"] in ("delivered", "skipped", "failed")):
                    return result["state"]
        except (httpx.HTTPError, TimeoutError, ValueError):
            pass
        return "unknown"

    async def lookup(self, export_id: str) -> str:
        return await self._receipt(export_id)

    async def ingest(self, export_id: str, session_text: str) -> str:
        """Submit once. Ambiguous receipts require reconciliation, never a retry."""
        if self.receipts is not None:
            return await self._receipt(export_id, session_text)
        # The legacy endpoint silently truncates the model input, including on JSON repair.
        full = len(session_text) > _LEGACY_SESSION_CHARS
        path = "/api/ingest-session/full" if full else "/api/ingest-session"
        try:
            response = await self.client.post(
                path, follow_redirects=False,
                json={"session_text": session_text, "fingerprint": export_id},
            )
            if response.status_code in (400, 401, 403, 404, 405, 413, 415, 422):
                return "failed"
            if response.status_code != 200:
                return "unknown"
            result = response.json()
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return "failed"
        except (httpx.HTTPError, TimeoutError, ValueError):
            return "unknown"

        if not isinstance(result, dict) or "error" in result:
            return "unknown"
        if full:
            if (result.get("fingerprint") != export_id
                    or type(result.get("input_bytes")) is not int
                    or result["input_bytes"] != len(session_text.encode("utf-8"))
                    or not {"items", "created", "merged"} <= result.keys()):
                return "unknown"
            if "skipped" in result and result["skipped"] != "no memorable content":
                return "unknown"
        if "skipped" in result:
            # A legacy "already_fed" marker is not proof of complete storage.
            if (result["skipped"] in ("too short", "no memorable content")
                    and all(type(result.get(k, 0)) is int and result.get(k, 0) == 0
                            for k in ("items", "created", "merged"))):
                return "skipped"
            return "unknown"
        created, merged = result.get("created"), result.get("merged")
        if any(type(n) is not int or n < 0 for n in (created, merged)):
            return "unknown"
        stored = created + merged
        # An item can fail independently and the endpoint can still return HTTP 200.
        if type(result.get("items")) is not int or result["items"] != stored:
            return "unknown"
        return "delivered" if stored else "failed"
