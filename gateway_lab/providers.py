"""One HTTP request per attempt. The caller supplies the isolated HTTPX transport."""

import json
from copy import deepcopy

from cynthia.gateway import _events
from cynthia.tools import ASK, SCHEMAS, ToolRequest
from .pricing import normalize


def alias(name):
    return name.replace(".", "__")


def tool_spec(name, schema_key):
    spec = {"name": alias(name), schema_key: SCHEMAS[name].model_json_schema()}
    if name == ASK:
        spec["description"] = ("需要用户做选择时，发起一张单选提问卡片。填写一个问题和 2 到 4 个不同选项，"
                               "不要添加字母编号。用户也可以自填或跳过。调用后本轮结束，等待用户回答。")
    return spec


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Repeated JSON field")
    return value


def request_body(payload, protocol, model):
    """Project only provider fields. Retain IDs across every tool/result pair."""
    body = {"model": model, "stream": True, "max_tokens": payload["max_output_tokens"]}
    names = payload["tool_names"]
    if protocol == "anthropic":
        body.update(system=payload["system"], messages=deepcopy(payload["messages"]))
        for message in body["messages"]:
            for block in message["content"]:
                if block["type"] == "tool_use":
                    block["name"] = alias(block["name"])
        if names:
            body["tools"] = [tool_spec(n, "input_schema")
                             for n in names]
        return body
    if protocol != "openai":
        raise ValueError("Unsupported provider")
    body["stream_options"] = {"include_usage": True}
    messages = [{"role": "system", "content": "\n".join(b["text"] for b in payload["system"])}]
    for m in payload["messages"]:
        blocks = m["content"]
        if blocks[0]["type"] == "tool_result":
            messages.append({"role": "tool", "tool_call_id": blocks[0]["tool_use_id"],
                             "content": blocks[0]["content"]})
            continue
        text = "\n".join(b["text"] for b in blocks if b["type"] == "text")
        message = {"role": m["role"], "content": text or None}
        if any(b["type"] == "image" for b in blocks):
            message["content"] = [
                {"type":"image_url","image_url":{"url":"data:image/jpeg;base64," + b["source"]["data"]}}
                if b["type"] == "image" else b for b in blocks
            ]
        block = blocks[-1]
        if block["type"] == "tool_use":
            message["tool_calls"] = [{"id": block["id"], "type": "function", "function": {
                "name": alias(block["name"]), "arguments": json.dumps(block["input"], ensure_ascii=False)
            }}]
        messages.append(message)
    body["messages"] = messages
    if names:
        body["parallel_tool_calls"] = False
        body["tools"] = [{"type": "function", "function": tool_spec(n, "parameters")} for n in names]
    return body


def require(condition):
    if not condition:
        raise ValueError("Invalid provider stream")


class Stream:
    """One sequential text/tool response. Do not authorize partial argument JSON."""

    def __init__(self, model, *, via_gateway=False):
        self.via_gateway = via_gateway
        self.model = model
        self.message_id = self.stop = self.call = self.block = None
        self.fragments = []
        self.public_note = ""
        self.index = 0
        self.usage = {}
        self.done = False

    def identity(self, data):
        require(data["model"] == self.model and isinstance(data["id"], str) and data["id"])
        if self.message_id is None:
            self.message_id = data["id"]
        require(data["id"] == self.message_id)

    def openai(self, event, data):
        require(event in (b"", b"message"))
        if data == b"[DONE]":
            require(self.stop and self.usage)
            self.done = True
            return
        obj = json.loads(data, object_pairs_hook=_unique)
        self.identity(obj)
        choices = obj["choices"]
        require(not obj.get("error") and not self.usage)
        if not choices:
            require(self.stop and choices == [] and obj.get("usage"))
            self.usage = obj["usage"]
            return
        require(not self.stop and len(choices) == 1 and choices[0]["index"] == 0)
        choice = choices[0]
        delta = choice["delta"]
        require(delta.get("role", "assistant") == "assistant" and not delta.get("function_call")
                and not delta.get("refusal"))
        # Only a provider's public summary, never raw thinking/reasoning fields.
        if isinstance(delta.get("reasoning_summary"), str):
            self.public_note = (self.public_note + delta["reasoning_summary"])[:2048]
        text = delta.get("content")
        require(not text or self.call is None)
        if calls := delta.get("tool_calls"):
            require(len(calls) == 1 and calls[0]["index"] == 0)
            part = calls[0]
            function = part["function"]
            if self.call is None:
                require(part["type"] == "function")
                self.call = (part["id"], function["name"])
            else:
                require(not part.get("id") and not function.get("name")
                        and part.get("type", "function") == "function")
            self.fragments.append(function.get("arguments", ""))
        if choice.get("finish_reason") is not None:
            self.stop = {"stop": "end_turn", "tool_calls": "tool_use",
                         "length": "max_tokens"}.get(choice["finish_reason"], "failed")
        if obj.get("usage") is not None:
            require(self.stop)
            self.usage = obj["usage"]
        return text

    def anthropic(self, event, data):
        obj = json.loads(data, object_pairs_hook=_unique)
        kind = obj["type"]
        require(event in (b"", kind.encode()))
        if kind == "ping":
            return
        if kind == "message_start":
            require(self.message_id is None and obj["message"]["role"] == "assistant")
            self.identity(obj["message"])
            self.usage = dict(obj["message"]["usage"])
            self.usage.pop("output_tokens", None)
            return
        require(self.message_id is not None)
        if kind == "message_stop":
            require(self.stop and self.block is None)
            self.done = True
            return
        require(not self.stop)
        if kind == "message_delta":
            require(self.block is None)
            self.stop = {"end_turn": "end_turn", "stop_sequence": "end_turn",
                         "tool_use": "tool_use", "max_tokens": "max_tokens"}.get(
                             obj["delta"]["stop_reason"], "failed")
            for key, value in obj["usage"].items():
                if key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                    require(key not in self.usage or self.usage[key] == value)
                self.usage[key] = value
            return
        require(obj["index"] == self.index)
        if kind == "content_block_start":
            require(self.block is None and self.call is None)
            block = obj["content_block"]
            self.block = block["type"]
            if self.block == "text":
                return block["text"]
            if self.via_gateway and self.block in ("thinking", "redacted_thinking"):
                return  # Never persist or display private reasoning or its signature.
            require(self.block == "tool_use" and block["input"] == {})
            self.call = (block["id"], block["name"])
        elif kind == "content_block_delta":
            delta = obj["delta"]
            if self.block == "text":
                require(delta["type"] == "text_delta")
                return delta["text"]
            if self.via_gateway and self.block == "thinking":
                require(delta["type"] in ("thinking_delta", "signature_delta"))
                return
            require(self.block == "tool_use" and delta["type"] == "input_json_delta")
            self.fragments.append(delta["partial_json"])
        elif kind == "content_block_stop":
            require(self.block is not None)
            self.block = None
            self.index += 1
        else:
            raise ValueError("Unsupported content block")

    def tool(self, payload):
        if self.stop in ("max_tokens", "failed"):
            return None
        require((self.stop == "tool_use") == bool(self.call))
        if not self.call:
            return None
        names = {alias(n): n for n in payload["tool_names"]}
        call_id, name = self.call
        raw = "".join(self.fragments)
        require(len(raw.encode()) <= 4096 and name in names)
        return ToolRequest(attempt_id=payload["attempt_id"], call_id=call_id, name=names[name],
                           args=json.loads(raw, object_pairs_hook=_unique)).model_dump()


class StreamProvider:
    def __init__(self, client, *, protocol, upstream, model, price, gateway_route=None):
        if protocol not in ("anthropic", "openai") or not model or not upstream or not price:
            raise ValueError("Incomplete provider configuration")
        self.gateway_route = gateway_route
        self.client, self.protocol = client, protocol
        self.upstream, self.model, self.price = upstream, model, price

    async def stream(self, payload):
        state = Stream(self.model, via_gateway=bool(self.gateway_route))
        body = request_body(payload, self.protocol, self.gateway_route or self.model)
        path = "/v1/messages" if self.protocol == "anthropic" else "/v1/chat/completions"
        parse = state.anthropic if self.protocol == "anthropic" else state.openai
        parts, length = [], 0
        async with self.client.stream("POST", path, json=body, follow_redirects=False) as response:
            require(response.status_code == 200 and response.headers.get(
                "content-type", "").partition(";")[0].strip().lower() == "text/event-stream")
            async for event, data in _events(response):
                if state.done:
                    # The running Gateway archives after message_stop. Let it finish the HTTP body.
                    require(data == b"[DONE]")
                    continue
                text = parse(event, data)
                if text is not None:
                    require(isinstance(text, str))
                    length += len(text)
                    require(length <= 32768)
                    if text:
                        parts.append(text)
                        yield text
                if state.done and not self.gateway_route:
                    break
        require(state.done)
        counts = normalize(self.protocol, state.usage)
        try:
            tool = state.tool(payload)
        except (ValueError, TypeError, RecursionError):
            # A malformed proposal can still have a valid provider bill.
            tool, state.stop = None, "failed"
        receipt = dict(attempt_id=payload["attempt_id"], upstream=self.upstream,
                       model=self.model, stop=state.stop, billing="settled", **counts,
                       unit=self.price.unit, amount_micros=self.price.micros(counts))
        result = {"text": "".join(parts), "receipt": receipt, "tool": tool}
        if state.public_note and payload["purpose"] == "chat" and not tool:
            result["thinking_summary"] = state.public_note
        yield result

    async def __call__(self, payload):
        async for item in self.stream(payload):
            if isinstance(item, dict):
                return item
        raise ValueError("Incomplete provider response")
