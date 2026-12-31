"""Build and probe a new relay configuration without calling a model or printing credentials."""
import argparse
import json
import os
from pathlib import Path

import httpx

from .relay import RelaySettings


def prepare(profile, prices, key, port, *, group="", channel="", reported_model=""):
    site, model = profile["chat"].split("::")
    if "::" in group or key == profile.get("brain_token"):
        raise ValueError("Invalid key or group")
    entries = [r for r in prices["model_prices"] if (r["upstream"],r["model"]) == (site,model)]
    if len(entries) != 1:
        raise ValueError("Verify the price for this model")
    route = "::".join([site,group,model]) if group else profile["chat"]
    rate = {k:v for k,v in entries[0].items() if k in
            ("input","output","cache_read","cache_write","price_type","price_per_call")}
    return RelaySettings(phone_token=profile["phone_token"], gateway_key=key, gateway_port=port,
        route=route, channel=channel, reported_model=reported_model, price=rate,
        unit="credits" if prices.get("upstream_currency",{}).get(site)=="积分" else "CNY",
        ask_user=profile.get("ask_user", True))


def verify(cfg, transport=None):
    with httpx.Client(base_url=f"http://127.0.0.1:{cfg.gateway_port}", transport=transport,
                      follow_redirects=False, trust_env=False, timeout=20) as client:
        if client.get("/api/usage/daily?days=1").status_code != 401:
            raise ValueError("Unexpected gateway authentication")
        client.headers["x-api-key"] = cfg.gateway_key.get_secret_value()
        if cfg.route not in {item["id"] for item in client.get("/v1/models").raise_for_status().json()["data"]}:
            raise ValueError("Exact model or group unavailable")
        if not isinstance(client.get("/api/usage/daily?days=1").raise_for_status().json()["today"],dict):
            raise ValueError("Missing gateway report")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--group", default="")
    p.add_argument("--channel", default="")
    p.add_argument("--reported-model", default="")
    p.add_argument("--key-file", type=Path, required=True)
    p.add_argument("--profile", type=Path, required=True)
    p.add_argument("--prices", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    os.umask(0o077)
    stage = "check trial input files and credentials"
    try:
        cfg = prepare(json.loads(args.profile.read_bytes()),json.loads(args.prices.read_bytes()),
                      args.key_file.read_text().strip(), args.port, group=args.group, channel=args.channel,
                      reported_model=args.reported_model)
        stage = "verify the original listener, gateway access, model ID, group and daily report"
        verify(cfg)
        stage = "write a new private relay file"
        data = cfg.model_dump()
        for k in ("gateway_key", "phone_token"):
            data[k] = getattr(cfg,k).get_secret_value()
        with args.output.open("x",encoding="utf-8") as f:
            json.dump(data,f,ensure_ascii=False)
    except Exception as exc:
        raise SystemExit(f"Cannot {stage} ({type(exc).__name__})") from None
    print("PASS original gateway auth, exact model and usage. No messages sent.")


if __name__ == "__main__":
    main()
