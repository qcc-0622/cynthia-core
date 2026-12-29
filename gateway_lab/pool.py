"""Single-dispatch adapter for the isolated Gateway's ordered summary targets."""

import asyncio
from copy import deepcopy
from uuid import uuid4

from cynthia.gateway import Charge, TOTALS


class SummaryPool:
    def __init__(self, *, model_ref, resolve, send, cool, allowed, unit, max_calls=1):
        if type(max_calls) is not int or not 1 <= max_calls <= 3 or unit not in ("CNY", "credits"):
            raise ValueError("Invalid summary policy")
        self.model_ref = model_ref
        self.resolve = resolve
        self.send = send
        self.cool = cool
        self.allowed = frozenset(allowed)
        self.unit = unit
        self.max_calls = max_calls

    async def run(self, ledger, payload):
        parent = payload["attempt_id"]
        targets, used_pool = self.resolve()
        seen, charges = set(), []
        text = ""
        # The legacy resolver may fall back to the default conversation model.
        # That fallback is outside this explicitly selected summary pool.
        for upstream, model in targets if used_pool else ():
            route = (upstream.name, model)
            if route not in self.allowed or route in seen:
                continue
            seen.add(route)
            key = uuid4().hex
            await asyncio.to_thread(ledger.reserve_dispatch, parent, key, *route)
            body = deepcopy(payload)
            body.update(attempt_id=key, model_ref=model)
            # Exactly one physical request. Unknown transport or billing outcomes
            # leave a durable pending record and never authorize a second call.
            reply = await self.send(upstream, body)
            charge = Charge.model_validate(reply["receipt"])
            if (charge.attempt_id != key or charge.unit != self.unit
                    or (charge.upstream, charge.model) != route):
                raise ValueError("Wrong dispatch identity or unit")
            item = charge.model_dump()
            await asyncio.to_thread(ledger.settle_dispatch, item)
            charges.append(item)
            if charge.stop == "end_turn":
                candidate = reply.get("text")
                if isinstance(candidate, str) and len(candidate) <= 32768 and not reply.get("tool"):
                    text = candidate
                break
            if (charge.stop != "failed" or reply.get("retryable") is not True
                    or reply.get("text") or reply.get("tool")):
                break
            self.cool(*route)
            if len(charges) >= self.max_calls:
                break

        if not charges:
            # The pool made no outbound request. Record a zero-cost local refusal.
            return {"receipt": {"attempt_id": parent, "model": self.model_ref,
                                "stop": "failed", "billing": "settled", "unit": self.unit,
                                **dict.fromkeys(TOTALS, 0)}}
        totals = {k: sum(c[k] for c in charges) for k in TOTALS}
        return {"text": text, "receipt": {**charges[-1], **totals, "attempt_id": parent,
                                         "charges": charges}}
