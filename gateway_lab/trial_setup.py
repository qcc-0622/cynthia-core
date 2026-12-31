"""Create a private, single-model snapshot. Use only with the pinned Gateway modules."""
import argparse
import json
import os
from pathlib import Path
from secrets import token_urlsafe

import httpx

from cynthia.privacy import sensitive
from .launch import Settings
from .pricing import Price


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def snapshot(data, inputs, target):
    from gateway import costs, upstream

    params = load(inputs / "trial.json")
    site, model = params["site"], params["model"]
    label = params.get("group", "")
    if not site or not model or "::" in site or "::" in model or len(site+"::"+model) > 128:
        raise ValueError("Check site and model")
    entries = [row for row in load(data/"upstreams.json") if row["name"] == site]
    if len(entries) != 1:
        raise ValueError("Expected one upstream")
    item = entries[0]
    upstream._normalize_item(item)
    source = upstream.Upstream(**item)
    url = httpx.URL(upstream.normalize_base_url(source.base_url))
    if (not source.is_active or source.wants_responses(model)
            or source.api_format not in ("anthropic", "openai") or url.scheme != "https"
            or not url.host or url.userinfo or url.fragment or url.query):
        raise ValueError("Unsupported upstream")
    group = source._select_key_group("chat", model=model, token_label=label)
    selected = (group or {}).get("label", "")
    if label and (selected != label or sum(g.get("label") == label for g in source.extra_keys) != 1):
        raise ValueError("No unambiguous matching key group")
    key = source.get_key("chat", model=model, token_label=label)
    if not key.strip():
        raise ValueError("No usable chat key")
    # Freeze just the resolved credential and price. Never copy the admin settings or keyring.
    settings = load(data/"settings.json")
    entry = costs._match_manual(settings.get("model_prices") or [], site, model, selected)
    if not entry and (data/"auto_prices.json").is_file():
        entry = costs._match_auto(load(data/"auto_prices.json")["prices"], site, model)
    credit = str((settings.get("upstream_currency") or {}).get(site)).strip() == costs.CREDIT_UNIT
    price = Price(entry, "credits" if credit else "CNY")
    rate = {k: str(v) for k, v in price.rates.items()}
    rate.update(upstream=site, model=model, price_type="per_call" if price.fixed else "token")
    gateway = dict(name=site, default_model=model, api_key=key,
                   api_format=source.api_format, base_url=str(url))
    config = dict(model_prices=[rate], upstream_currency={site:costs.CREDIT_UNIT} if credit else {})
    persona = (inputs/"persona.txt").read_text(encoding="utf-8").strip()
    if not persona or len(persona) > 32768 or sensitive(persona):
        raise ValueError("Check persona")
    port = params["brain_loopback_port"]
    brain = (inputs/"brain.token").read_text(encoding="utf-8").strip()
    if brain == key or port == 18765 or not brain.isascii() or not brain.isprintable():
        raise ValueError("Check local memory settings")
    profile = dict(phone_token=token_urlsafe(32), brain_token=brain,
                   brain_loopback_port=port, brain_url=f"http://127.0.0.1:{port}",
                   directory="/var/lib/lune-trial", persona_file="/etc/lune-trial/persona.txt",
                   chat=site+"::"+model, ask_user=True)
    Settings(**profile)
    target.mkdir(mode=0o700)
    for name, content in (("persona.txt", persona), ("config.json", profile),
                          ("upstreams.json", [gateway]), ("settings.json", config)):
        with (target/name).open("x", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("data", "inputs", "target"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    try:
        snapshot(args.data, args.inputs, args.target)
    except Exception as exc:
        raise SystemExit(f"Trial setup failed ({type(exc).__name__}). Check the private inputs and paths.") from None
    print("Fresh private snapshot created. No credentials printed.")
