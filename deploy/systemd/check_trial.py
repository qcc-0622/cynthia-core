"""No messages or chargeable calls. Verify loopback or the reviewed HTTPS origin."""
import argparse
import json
from pathlib import Path
import sys
import httpx


def check(client, phone, *, relay=False):
    url = "/api/companion/v1/bootstrap"
    for token in ("", "invalid"):
        headers = {"Authorization":"Bearer " + token} if token else {}
        if client.get(url, headers=headers).status_code != 401:
            raise RuntimeError("Missing device protection")
    response = client.get(url, headers={"Authorization":"Bearer " + phone})
    if response.status_code != 200 or "no-store" not in response.headers.get("cache-control", ""):
        raise RuntimeError("Invalid device or cache policy")
    result = response.json()
    if result["server_version"] != "0.9.1" or not all(
            result["features"][k] for k in ("tool_details", "ask_user", "tool_activity")):
        raise RuntimeError("Unexpected server capabilities")
    if relay:
        if not result["features"].get("gateway_pipeline"):
            raise RuntimeError("Old trial is still running")
        daily = client.get("/api/companion/v1/usage/daily?days=1",
                           headers={"Authorization":"Bearer "+phone}).raise_for_status().json()
        if daily.get("source") != "gateway_archive":
            raise RuntimeError("Wrong statistics source")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--https-host", help="Operator-verified existing HTTPS hostname, no port or path")
    p.add_argument("--relay", action="store_true")
    args = p.parse_args()
    if args.https_host:
        url = httpx.URL("https://" + args.https_host)
        if url.host != args.https_host or url.port or url.userinfo or url.path != "/" or url.query or url.fragment:
            raise ValueError("Expected a hostname")
    else:
        url = "http://127.0.0.1:18765"
    name = "relay.json" if args.relay else "config.json"
    phone = json.loads((Path("/etc/lune-trial")/name).read_bytes())["phone_token"]
    transport = httpx.HTTPTransport(retries=0 if args.https_host else 4, trust_env=False)
    with httpx.Client(base_url=url, transport=transport, trust_env=False, follow_redirects=False, timeout=8) as client:
        check(client, phone, relay=args.relay)
    print("PASS device auth, cache policy, version and owner capabilities. No chat sent.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"Trial check failed ({type(exc).__name__}). Verify listener, TLS, route and device configuration.")
