"""Lune -> the already running Cynthia Gateway. No provider key or Ombre client here."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, FastAPI, HTTPException, Query
import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
import uvicorn

from cynthia.api import create_app
from cynthia.gateway import GatewayError, Incomplete, Receipt
from cynthia.integration import Services
from cynthia.privacy import sensitive
from cynthia.tools import ASK, ToolRequest, revision
from .ledger import Ledger
from .pricing import Price
from .providers import StreamProvider


class RelaySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    gateway_port: int = Field(ge=1, le=65535)
    gateway_key: SecretStr
    phone_token: SecretStr
    route: str = Field(max_length=256)
    # Omit to follow the Gateway default, or copy the existing client channel.
    channel: str = Field(default="", max_length=160, pattern=r"^[A-Za-z0-9_.:/@-]*$")
    reported_model: str = Field(default="", max_length=256)
    unit: Literal["CNY", "credits"]
    price: dict = Field(repr=False)
    ask_user: bool = True

    @model_validator(mode="after")
    def validate_settings(self):
        parts = self.route.split("::")
        if (len(parts) not in (2, 3) or any(not part.strip() or part != part.strip()
                or not part.isprintable() for part in parts) or len(parts[0]) > 128
                or any(sensitive(v) for v in (self.route, self.reported_model, self.channel))):
            raise ValueError("Expected an exact gateway model ID")
        key, phone = self.gateway_key.get_secret_value(), self.phone_token.get_secret_value()
        if (not key or key == phone or len(phone) < 24 or
                not all(33 <= ord(c) <= 126 for c in key + phone)):
            raise ValueError("Use separate gateway and phone credentials")
        Price(self.price, self.unit)
        return self


class GatewayRelay:
    """Only the authenticated local Messages endpoint can generate a reply."""
    approval_token = None

    def __init__(self, client, cfg, path):
        self.route = cfg.route
        self.ledger = Ledger(path)
        self.provider = StreamProvider(client, protocol="anthropic", gateway_route=cfg.route,
            upstream=cfg.route.split("::")[0], model=cfg.reported_model or cfg.route.split("::")[-1],
            price=Price(cfg.price, cfg.unit))

    async def available_tools(self, names):
        return []  # Only Core's local question card is declared here.

    async def lookup(self, attempt):
        return await asyncio.to_thread(self.ledger.lookup, attempt)

    async def lookup_tool(self, key):
        return None

    async def infer(self, payload):
        allowed = payload["tool_names"]
        if (payload["purpose"] != "chat" or payload["model_ref"] != self.route or
                allowed not in ([], [ASK]) or payload["toolset_revision"] != revision(allowed)):
            raise GatewayError("Invalid relay request")
        if await asyncio.to_thread(self.ledger.admit, payload, 0, {}):
            raise GatewayError("Already dispatched")
        async for item in self.provider.stream(payload):
            if isinstance(item, str):
                yield item
                continue
            receipt = Receipt.model_validate(item["receipt"]).model_dump(exclude_none=True)
            tool = ToolRequest.model_validate(item["tool"]) if item["tool"] else None
            if (receipt["attempt_id"] != payload["attempt_id"] or
                    (tool and (tool.name not in allowed or tool.attempt_id != payload["attempt_id"]))):
                raise GatewayError("Invalid gateway response")
            await asyncio.to_thread(self.ledger.settle, payload, receipt, item["text"], tool)
            if receipt["stop"] != ("tool_use" if tool else "end_turn"):
                raise Incomplete(receipt)
            if tool:
                yield tool
            yield receipt
            return
        raise GatewayError("Missing final receipt")


def owner_reads(client):
    router = APIRouter()

    @router.get("/usage/daily")
    async def daily(days: int = Query(14, ge=1, le=90), day_start_hour: int = Query(5, ge=0, le=23)):
        # The Gateway archives these messages. Adding local receipts would count them twice.
        try:
            response = await client.get("/api/usage/daily",
                params={"days": days, "day_start_hour": day_start_hour}, timeout=8)
            response.raise_for_status()
            report = response.json()
            if not isinstance(report["today"], dict) or not isinstance(report["daily"], list):
                raise ValueError
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(502) from None
        return dict(report, source="gateway_archive")

    return router


def build(cfg, state, persona, *, transport=None):
    if not persona.strip() or len(persona) > 32768 or sensitive(persona):
        raise ValueError("Invalid persona")
    headers = {"x-api-key": cfg.gateway_key.get_secret_value(), "anthropic-version": "2023-06-01"}
    if cfg.channel:
        headers["X-Channel"] = cfg.channel
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg.gateway_port}", headers=headers,
        timeout=httpx.Timeout(160, connect=4), follow_redirects=False, trust_env=False, transport=transport)
    relay = GatewayRelay(client, cfg, state/"inference.db")
    services = Services(relay, None, persona, cfg.route, export_delay=None,
                        ask_user=cfg.ask_user, gateway_managed=True)
    core = create_app(state/"core.db", {cfg.phone_token.get_secret_value(): "phone"},
                      services=services, life_binding="phone", owner_reads=owner_reads(client))

    @asynccontextmanager
    async def lifespan(app):
        async with client, core.router.lifespan_context(core):
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, openapi_url=None, redoc_url=None)
    app.mount("/api/companion", core)
    return app


def main():
    os.umask(0o077)
    state = Path(os.environ["STATE_DIRECTORY"])
    port = int(os.environ.get("LUNE_PORT", "18765"))
    if (os.geteuid() == 0 or not state.is_dir() or state.resolve() != state or
            not 1024 <= port <= 65535 or any(p.is_symlink() for p in state.glob("*.db*"))):
        raise SystemExit("Check dedicated user, state directory and listener")
    cfg = RelaySettings.model_validate_json(Path(os.environ["CYNTHIA_CONFIG"]).read_bytes())
    if cfg.gateway_port == port:
        raise SystemExit("Refusing to send traffic back into Lune")
    persona = Path(os.environ["LUNE_PERSONA"]).read_text(encoding="utf-8").strip()
    uvicorn.run(build(cfg, state, persona), host="127.0.0.1", port=port, workers=1,
                access_log=False, timeout_graceful_shutdown=35)


if __name__ == "__main__":
    main()
