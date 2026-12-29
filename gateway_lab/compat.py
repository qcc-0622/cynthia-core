"""Opt-in, text-only gateway adapters. No archive scraping or client tool dispatch."""

import asyncio
import hashlib
import json
import re
import time

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from cynthia.api import Message
from cynthia.store import Conflict

MODEL = "cynthia"
OPENAI = "/v1/chat/completions"
ANTHROPIC = "/v1/messages"
MODELS = "/v1/models"
MAX_BODY = 512 * 1024
NO_STORE = {"Cache-Control": "no-store"}


def validate_clients(clients, reserved_keys, reserved_names):
    if (any(not isinstance(key, str) or not key.isascii() or not key.isprintable()
            or not key or " " in key or key in reserved_keys for key in clients)
            or any(not isinstance(name, str) or not name or name != name.strip()
                   or name in reserved_names or name in reserved_keys or name in clients or name == "core"
                   for name in clients.values())
            or len(set(clients.values())) != len(clients)):
        raise ValueError("Compatibility credentials and sources must be distinct")


def _text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        raise ValueError
    parts = []
    for part in content:
        if (not isinstance(part, dict) or part.get("type") != "text"
                or not isinstance(part.get("text"), str)):
            raise ValueError
        parts.append(part["text"])
    return "".join(parts)


def parse(body, key):
    """Only the final user text is authoritative. Prior text identifies a retry."""
    if (not isinstance(body, dict) or body.get("model") != MODEL
            or type(body.get("stream", False)) is not bool
            or type(body.get("n", 1)) is not int or body.get("n", 1) != 1
            or any(body.get(k) for k in ("tools", "functions", "tool_choice", "function_call",
                                          "response_format", "audio", "modalities"))):
        raise ValueError
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError
    history = []
    for item in messages:
        if (not isinstance(item, dict) or item.get("role") not in ("user", "assistant", "system")
                or any(item.get(k) for k in ("tool_calls", "tool_call_id", "function_call"))):
            raise ValueError
        if item["role"] != "system":
            history.append((item["role"], _text(item.get("content"))))
    if messages[-1]["role"] != "user":
        raise ValueError
    # Reject known Orange Chat synthetic users as well as the proactive header.
    text = history[-1][1]
    if any(marker in text for marker in ("<scheduled-fire ", "这不是用户的新消息",
                                          "[KEEPALIVE_NOOP]", "请只回复 [PASS] 即可，不要强行找话题。")):
        raise ValueError
    if key is not None:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", key):
            raise ValueError
        external_id = "id:" + key
    else:
        # Clients with static custom headers can only replay an identical transcript.
        raw = json.dumps(history, ensure_ascii=False, separators=(",", ":")).encode()
        external_id = "text:" + hashlib.sha256(raw).hexdigest()
    return Message(client_message_id=external_id, content=text)


def _error(status, code):
    return JSONResponse({"type": "error", "error": {"type": code, "message": code}},
                        status_code=status, headers=NO_STORE)


def _frame(data, name=None):
    prefix = f"event: {name}\n" if name else ""
    return prefix + "data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n\n"


def _openai(text, usage, stream):
    tokens = {"prompt_tokens": usage["input"], "completion_tokens": usage["output"],
              "total_tokens": usage["input"] + usage["output"],
              "prompt_tokens_details": {"cached_tokens": usage["cache_read"]}}
    base = {"id": "chatcmpl-" + usage["message_id"], "model": MODEL, "created": int(time.time())}
    message = {"role": "assistant", "content": text}
    if not stream:
        return {**base, "object": "chat.completion", "usage": tokens,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
    base["object"] = "chat.completion.chunk"
    return (_frame({**base, "choices": [{"index": 0, "delta": message, "finish_reason": None}]})
            + _frame({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                      "usage": tokens}) + "data: [DONE]\n\n")


def _anthropic(text, usage, stream):
    tokens = {"input_tokens": usage["uncached_input"], "output_tokens": usage["output"],
              "cache_read_input_tokens": usage["cache_read"],
              "cache_creation_input_tokens": usage["cache_write"]}
    message = {"id": "msg_" + usage["message_id"], "type": "message", "role": "assistant",
               "model": MODEL, "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": tokens}
    if not stream:
        return {**message, "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}
    message["usage"] = {**tokens, "output_tokens": 0}
    events = [
        ("message_start", {"message": message}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": tokens}),
        ("message_stop", {}),
    ]
    return "".join(_frame({"type": name, **data}, name) for name, data in events)


async def _completed(runtime, turn_id):
    async with asyncio.timeout(70):
        while True:
            signal = runtime.changed
            state, text, usage = await asyncio.to_thread(runtime.store.selected_reply, turn_id)
            if state not in ("queued", "running"):
                return state, text, usage
            await signal.wait()


class CompatibleChat:
    """Only dedicated server-bound credentials select this adapter on the host."""

    def __init__(self, app, *, clients, companion):
        self.app = app
        self.clients = clients
        self.companion = companion

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in (OPENAI, ANTHROPIC, MODELS):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        credentials = headers.getlist("x-api-key") + [
            h[7:] if h.startswith("Bearer ") else None for h in headers.getlist("authorization")]
        if not any(k in self.clients for k in credentials):
            return await self.app(scope, receive, send)
        if len(credentials) != 1:
            response = _error(401, "ambiguous_credentials")
        elif scope["path"] == MODELS and scope["method"] == "GET":
            response = JSONResponse({"object": "list", "data": [
                {"id": MODEL, "type": "model", "object": "model", "display_name": MODEL,
                 "created": 0, "owned_by": "gateway"}]}, headers=NO_STORE)
        elif scope["method"] != "POST" or scope["path"] == MODELS:
            response = _error(405, "unsupported_method")
        else:
            response = await self.chat(Request(scope, receive), self.clients[credentials[0]])
        await response(scope, receive, send)

    async def chat(self, request, source):
        if any(value.lower() != "false" for value in request.headers.getlist("x-proactive")):
            return _error(422, "background_request")
        data = bytearray()
        async for chunk in request.stream():
            if len(chunk) + len(data) > MAX_BODY:
                return _error(413, "request_too_large")
            data.extend(chunk)
        try:
            body = json.loads(data)
            if len(request.headers.getlist("idempotency-key")) > 1:
                raise ValueError
            message = parse(body, request.headers.get("idempotency-key"))
        except (ValueError, RecursionError):
            return _error(422, "unsupported_chat_input")
        runtime = self.companion.state.runtime
        try:
            receipt, _ = await runtime.submit(source, message.client_message_id, message.content)
            state, text, usage = await _completed(runtime, receipt["turn_id"])
        except Conflict:
            return _error(409, "message_conflict")
        except TimeoutError:
            return _error(504, "pending_retry_same_id")
        if state != "completed" or not usage:
            return _error(409 if state in ("cancelled", "deleted") else 502, "reply_unavailable")
        encode = _anthropic if request.scope["path"] == ANTHROPIC else _openai
        result = encode(text, usage, body.get("stream", False))
        headers = {**NO_STORE, "X-Companion-Turn": receipt["turn_id"]}
        if isinstance(result, str):
            # Deliberately publish only the committed answer, never an internal tool step.
            return Response(result, headers=headers, media_type="text/event-stream")
        return JSONResponse(result, headers=headers)
