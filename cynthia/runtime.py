"""One generation worker per SQLite database. Optional isolated integration workers."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from types import SimpleNamespace
from uuid import uuid4

from .context import ContextOverflow
from .gateway import Incomplete, ToolDenied
from .integration import Services
from .metrics import Sample
from .privacy import sensitive
from .quotes import QuoteFilter
from .store import Store
from .tools import ASK, MAX_CALLS, NOTE, ToolCall, ToolRequest, continuation, revision

Model = Callable[[list[dict]], AsyncIterator[str]]
log = logging.getLogger(__name__)
APPROVAL_WAIT = 15


async def mock_model(messages: list[dict]) -> AsyncIterator[str]:
    """Deterministic fixture whose reply depends on earlier turns."""
    latest = messages[-1]["content"]
    interview = any(
        m["role"] == "user" and "面试" in m["content"] for m in messages[:-1]
    )
    if interview and "结束" in latest:
        reply = "辛苦了！面试感觉怎么样？"
    elif "面试" in latest:
        reply = "祝你顺利。结束再聊也行。"
    else:
        reply = f"模拟回复：收到第 {len(messages) // 2 + 1} 轮消息。"
    for character in reply:
        await asyncio.sleep(0.03)
        yield character


class Runtime:
    def __init__(self, store: Store, model: Model, writer: ThreadPoolExecutor,
                 services: Services | None = None):
        self.services = services
        store.services = services
        self.last_recall = None
        self.delivery_ready = asyncio.Event()
        self.export_ready = asyncio.Event()
        self.mood_ready = asyncio.Event()
        self.writer = writer
        self.store = store
        self.model = model
        self.work = asyncio.Event()
        self.work.set()  # Resume queued inputs on startup.
        self.changed = asyncio.Event()
        self.active: tuple[str, asyncio.Task] | None = None
        self.preview: list[str] = []
        self.attempt: str | None = None
        self.pending_approval = None
        self.profile_revision = 0
        self.quote: dict | None = None
        self.ask: dict | None = None
        self._sink = self._preview

    async def write(self, operation, *args, **kwargs):
        # One writer. Its executor drains before releasing the process lock,
        # even if the coroutine awaiting a SQLite commit has been cancelled.
        call = partial(operation, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(self.writer, call)

    async def submit(self, device, client_message_id, content, reply_to=None, attachment=None, replace=None,
                     telegram=None, channel_input=None, **options):
        """One acceptance point for native and compatible gateway clients."""
        receipt, created = await self.write(
            self.store.submit, device, client_message_id, content, reply_to, attachment, replace, telegram,
            channel_input, **options
        )
        if created:
            self.notify()
            self.work.set()
        return receipt, created

    def notify(self):
        # Subscribers capture the event before reading SQLite. A write during
        # replay makes the next wait return immediately. No per-client queues.
        self.changed.set()
        self.changed = asyncio.Event()

    def cancel_active(self, turn_id: str, attempt_id: str | None):
        if self.active and self.active[0] == turn_id and self.attempt == attempt_id:
            self.attempt = None
            self.active[1].cancel()

    async def run(self):
        recover = False
        while True:
            try:
                if recover:
                    await self.write(self.store.interrupt_running)
                    self.notify()
                    recover = False
                # Poll occasionally in case an HTTP caller left just after COMMIT.
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.work.wait(), timeout=5)
                self.work.clear()
                while job := await self.write(self.store.claim):
                    await self._process(job)
            except Exception as exc:
                # Do not include messages, tokens or model responses in logs.
                log.error("Worker unavailable (%s)", type(exc).__name__)
                recover = True
                await asyncio.sleep(1)
                self.work.set()

    async def _process(self, job: dict):
        turn_id, attempt = job["id"], job["attempt_id"]
        self.preview = []
        self.quote = None
        self.ask = None
        self.attempt = attempt
        task = asyncio.create_task(self._generate(job))
        self.active = (turn_id, task)
        self.notify()
        try:
            await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # Startup recovery handles a shutdown in mid-generation.
            # If the model cancelled itself the worker still needs to release
            # its claim. This does nothing when the API already cancelled it.
            await self.write(self.store.fail, turn_id, attempt)
        except ContextOverflow:
            await self.write(self.store.fail, turn_id, attempt, "context_overflow")
        except Exception as exc:
            log.warning("Turn %s failed (%s)", turn_id, type(exc).__name__)
            await self.write(self.store.fail, turn_id, attempt)
        finally:
            self.active = None
            self.attempt = None
            self.preview = []
            self.quote = None
            self._sink = self._preview
            # Release the original pending export even after failed regeneration.
            self.export_ready.set()
            self.notify()

    async def _generate(self, job: dict):
        # Cancellation may have won immediately after claim, before active was set.
        current = await asyncio.to_thread(self.store.turn, job["id"])
        if current["state"] != "running" or current["attempt_id"] != self.attempt:
            return
        sample = None
        attempt = job["attempt_id"]

        def found(quote):
            if self.attempt == attempt:
                self.quote = {"turn_id": job["id"], "attempt_id": attempt, **quote}
                self.notify()

        reply = QuoteFilter(job.get("quote_scope", []), self._preview, found)
        self._sink = reply.feed
        async with asyncio.timeout(180 if self.services and self.services.gateway_managed else 60):
            if self.services:
                sample = await self._infer(job, self.services, current["memory_disabled"])
            else:
                async for chunk in self.model(job["messages"]):
                    reply.feed(chunk)
        reply.close()
        answer = "".join(self.preview)
        ask = self.ask
        if ask:
            # The visible preamble (if any) stays; the card's question closes the bubble.
            answer = (answer.strip() + "\n\n" + ask["question"]) if answer.strip() else ask["question"]
        if not answer.strip():
            raise ValueError("Empty answer")
        delay = self.services.export_delay if self.services else None
        quote = self.quote
        if quote:
            quote = {k: quote[k] for k in ("source_message_id", "text", "start", "end")}
        committed = await self.write(
            self.store.complete, job["id"], job["attempt_id"], answer, export_delay=delay, sample=sample,
            quote=quote, ask=ask,
        )
        if committed:
            self.delivery_ready.set()
        if committed and self.store.life.capture and self.services and self.services.mood_models:
            self.mood_ready.set()

    def _preview(self, chunk: str):
        if chunk:
            self.preview.append(chunk)
            self.notify()

    async def _stream_inference(self, services, payload, on_text):
        """Use a private sink for summaries. Reconciliation never fabricates timings."""
        started = time.monotonic()
        first_delta_ms = None
        tool = None
        try:
            async for event in services.gateway.infer(payload):
                if isinstance(event, str):
                    if event and first_delta_ms is None:
                        first_delta_ms = round((time.monotonic() - started) * 1000)
                    on_text(event)
                elif isinstance(event, ToolRequest):
                    tool = event
                else:
                    elapsed = (time.monotonic() - started) * 1000
                    await self.write(self.store.settle_usage, event, first_delta_ms=first_delta_ms)
                    return tool, Sample(event["attempt_id"], elapsed, services.window.limit, event.get("thinking_summary", ""))
        except Incomplete as exc:
            await self.write(self.store.settle_usage, exc.receipt, first_delta_ms=first_delta_ms)
            raise
        raise RuntimeError("Missing inference receipt")

    async def _summarize(self, job, history, services):
        policy = services.summary
        cached = job["cached"]
        if cached and cached["model_ref"] != policy.model_ref:
            cached = None
        after = cached["through_seq"] if cached else 0
        if not history.older or history.older[-1].seq <= after:
            return cached
        batch = await asyncio.to_thread(
            self.store.summary_batch, after, history.target(policy.batch_size), policy.batch_size
        )
        request = policy.request(cached["text"] if cached else "", batch)
        if not request:
            return cached
        payload, through = request
        if not await self.write(
            self.store.reserve_summary, job, payload["attempt_id"], policy.model_ref
        ):
            return cached
        fragments = []
        try:
            async with asyncio.timeout(policy.timeout):
                await self._stream_inference(services, payload, fragments.append)
        except Exception as exc:
            log.warning("Summary unavailable (%s)", type(exc).__name__)
            return cached
        text = "".join(fragments).strip()
        if not text or sensitive(text) or policy.window.count(text) > policy.window.output:
            return cached
        if await self.write(self.store.save_summary, job, policy.model_ref, through, text):
            return {"model_ref": policy.model_ref, "through_seq": through, "text": text}
        return None

    async def _infer(self, job: dict, services: Services, memory_disabled: bool):
        self.last_recall = None
        if services.gateway_managed:
            # The original gateway both recalls and archives. Never retry via a direct model.
            if memory_disabled or sensitive(job["messages"][-1]["content"]):
                raise ValueError("Archived route unavailable")
            pairs = await asyncio.to_thread(self.store.gateway_history, job["id"])
            payload = services.gateway_payload(job, pairs)
            if services.ask_user and await asyncio.to_thread(self.store.ask_allowed, job["id"]):
                payload.update(tool_names=[ASK], toolset_revision=revision([ASK]))
            reserved = await self.write(self.store.reserve_inference, job["id"], job["attempt_id"],
                                        services.model_ref, "unavailable", require_archive=True)
            if reserved is None:
                raise RuntimeError("Paused or stale turn")
            tool, sample = await self._stream_inference(services, payload, self._sink)
            if tool is not None:
                await self._ask(job, tool, used_memory=True)
            return sample
        history = services.history(job)
        cached = None
        if services.summary and not memory_disabled:
            cached = await self._summarize(job, history, services)
            current = await asyncio.to_thread(self.store.turn, job["id"])
            if current["state"] != "running" or current["attempt_id"] != job["attempt_id"]:
                return
            memory_disabled = current["memory_disabled"]
        memory, state = "", "unavailable"
        if not memory_disabled and not sensitive(job["messages"][-1]["content"]):
            memory, state = await services.recall(job["messages"][-1]["content"])
        selected = []
        if services.tools:
            with suppress(TimeoutError):
                async with asyncio.timeout(2):
                    tools = await asyncio.to_thread(self.store.permitted_tools, services.tools)
                    if tools:
                        selected = await services.gateway.available_tools(tools)
        allowed = await self.write(
            self.store.reserve_inference, job["id"], job["attempt_id"], services.model_ref, state
        )
        if allowed is None:
            raise RuntimeError("Inactive or duplicate attempt")
        payload = services.prepare(job, history, None if allowed == "disabled" else cached,
                                   memory if allowed == "ok" else "")
        if (allowed == "ok" and memory and any(
                b.get("text") == f"【Ombre 参考资料】\n{memory}\n【当前消息】\n"
                for b in payload["messages"][-1]["content"])):
            self.last_recall = (job["id"], job["attempt_id"], memory[:4096])
        if services.ask_user and await asyncio.to_thread(self.store.ask_allowed, job["id"]):
            selected = sorted({*selected, ASK})
        payload["tool_names"] = selected
        payload["toolset_revision"] = revision(selected)
        if not selected or selected == [ASK]:
            # A question card has no hidden intermediate step, so text can stream as usual.
            tool, sample = await self._stream_inference(services, payload, self._sink)
            if tool is not None:
                await self._ask(job, tool, used_memory=allowed != "disabled")
            return sample
        return await self._with_tools(job, services, payload, used_memory=allowed != "disabled")

    async def _ask(self, job, tool, *, used_memory):
        """End the turn on a question card. Core answers it; nothing is dispatched."""
        if tool.name != ASK:
            raise ValueError("Unexpected tool")
        call = SimpleNamespace(name=ASK, action_key=uuid4().hex, attempt_id=tool.attempt_id)
        reserved = await self.write(self.store.reserve_tool, job, call, used_memory=used_memory)
        self.notify()
        if not reserved:
            raise RuntimeError("Inactive tool request")
        self.ask = {"question": tool.args["question"].strip(),
                    "options": [o.strip() for o in tool.args["options"]], "action_key": call.action_key}

    def proposal(self, turn_id):
        pending = self.pending_approval
        if not pending:
            return None
        view, answer = pending
        if (answer.done() or view["turn_id"] != turn_id or time.time() >= view["expires_at"]
                or view["generation_id"] != self.attempt):
            return None
        return view

    def decide(self, turn_id, approval_id, approve):
        view = self.proposal(turn_id)
        if not view or view["approval_id"] != approval_id:
            return False
        self.pending_approval[1].set_result(approve)
        return True

    async def _request_approval(self, job, call):
        answer = asyncio.get_running_loop().create_future()
        view = {"turn_id": job["id"], "generation_id": job["attempt_id"],
                "approval_id": call.approval_id, "name": call.name, "args": dict(call.args),
                "expires_at": time.time() + APPROVAL_WAIT, "execution_deadline": call.deadline,
                "tool_amount_micros": 0}
        self.pending_approval = (view, answer)
        try:
            approved = await asyncio.wait_for(answer, timeout=APPROVAL_WAIT)
            return "approved" if approved else "denied"
        except TimeoutError:
            return "expired"
        finally:
            self.pending_approval = None

    async def _with_tools(self, job, services, payload, *, used_memory):
        seen_ids, seen_args = set(), set()
        while True:
            # A model may emit private text before tool_use. Only expose the final step.
            fragments = []
            tool, sample = await self._stream_inference(services, payload, fragments.append)
            text = "".join(fragments)
            if tool is None:
                self._sink(text)
                return sample
            if tool.name == ASK:
                self._sink(text)
                await self._ask(job, tool, used_memory=used_memory)
                return sample
            signature = (tool.name, json.dumps(tool.args, sort_keys=True, ensure_ascii=False))
            if (len(seen_ids) >= MAX_CALLS or tool.call_id in seen_ids
                    or signature in seen_args):
                raise ValueError("Tool loop stopped")
            seen_ids.add(tool.call_id)
            seen_args.add(signature)
            write = tool.name == NOTE
            call = ToolCall(**tool.model_dump(), run_id=job["run_id"], action_key=uuid4().hex,
                            toolset_revision=payload["toolset_revision"],
                            approval_id=uuid4().hex if write else None,
                            deadline=int(time.time()) + (24 if write else 6))
            decision = await self._request_approval(job, call) if write else None
            reserved = await self.write(self.store.reserve_tool, job, call, used_memory=used_memory,
                                        decision=decision)
            self.notify()
            if not reserved:
                raise RuntimeError("Inactive tool request")
            if write and decision != "approved":
                raise RuntimeError("Write not approved")
            try:
                async with asyncio.timeout(5):
                    if write:
                        try:
                            await services.gateway.approve(call)
                        except (Exception, asyncio.CancelledError):
                            # Grant issuance cannot perform the action. No dispatch was attempted.
                            await self.write(self.store.not_dispatched, call.action_key)
                            raise
                    result = await services.gateway.call_tool(call)
            except ToolDenied as exc:
                await self.write(self.store.settle_tool, exc.audit)
                self.notify()
                raise
            settled = await self.write(self.store.settle_tool, result, call=call)
            self.notify()
            if not settled:
                raise RuntimeError("Duplicate tool result")
            attempt = uuid4().hex
            payload = continuation(payload, text, tool, result.result, attempt)
            if services.window.remaining(payload) < 0:
                raise ContextOverflow
            if not await self.write(self.store.reserve_followup, job, call.action_key, attempt,
                                    used_memory=used_memory):
                raise RuntimeError("Inactive tool follow-up")

    async def reconcile(self):
        """Look up unresolved charges and actions without replaying them."""
        while True:
            try:
                pending = await asyncio.to_thread(self.store.pending_usage, include_running=False)
                for attempt in pending:
                    if attempt == self.attempt:
                        continue
                    try:
                        async with asyncio.timeout(10):
                            receipt = await self.services.gateway.lookup(attempt)
                        if receipt is not None:
                            await self.write(self.store.settle_usage, receipt)
                    except Exception as exc:
                        log.warning("Receipt unavailable (%s)", type(exc).__name__)
                for key in await asyncio.to_thread(self.store.unknown_tools):
                    try:
                        async with asyncio.timeout(5):
                            audit = await self.services.gateway.lookup_tool(key)
                        if audit is not None:
                            await self.write(self.store.settle_tool, audit)
                            self.notify()
                    except Exception as exc:
                        log.warning("Tool audit unavailable (%s)", type(exc).__name__)
                if self.services.ombre is not None and self.services.ombre.receipts is not None:
                    for key in await asyncio.to_thread(self.store.unknown_exports):
                        try:
                            async with asyncio.timeout(5):
                                state = await self.services.ombre.lookup(key)
                            if state != "unknown":
                                await self.write(self.store.reconcile_export, key, state)
                        except Exception as exc:
                            log.warning("Memory receipt unavailable (%s)", type(exc).__name__)
            except Exception as exc:
                log.error("Reconciliation unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(60)

    async def export(self):
        """Sleep until the next deadline or a new commit. Never resend unknowns."""
        while True:
            try:
                self.export_ready.clear()
                due = await asyncio.to_thread(self.store.next_export_due)
                if due is None:
                    await self.export_ready.wait()
                    continue
                delay = due - time.time()
                if delay > 0:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.export_ready.wait(), min(delay, 60))
                    continue
                item = await self.write(self.store.claim_export)
                if item is None:
                    continue
                try:
                    async with asyncio.timeout(65):
                        state = await self.services.ombre.ingest(item["id"], item["session_text"])
                except Exception:
                    state = "unknown"
                await self.write(self.store.finish_export, item["id"], state)
            except Exception as exc:
                log.error("Memory worker unavailable (%s)", type(exc).__name__)
                await asyncio.sleep(1)
