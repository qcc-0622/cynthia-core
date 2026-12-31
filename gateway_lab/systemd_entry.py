"""Single-process Linux deployment. Run inside the dedicated Gateway checkout."""
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sys

import uvicorn
from fastapi import FastAPI

from .launch import Settings, build


def preflight(cfg, root, state, env):
    if sys.version_info < (3, 11):
        raise ValueError("Use a separate Python 3.12 virtual environment")
    if (root/".env").exists() or not (root/"gateway/main.py").is_file():
        raise ValueError("Use a dedicated Gateway checkout without a .env file")
    data = root/"data"
    if data.is_symlink() or not data.is_dir() or not os.access(data, os.W_OK):
        raise ValueError("Gateway data directory must be separate and writable")
    for key in ("DB_PATH", "UPSTREAMS_FILE", "AUTO_PRICES_FILE"):
        if key in env:
            raise ValueError("Use the dedicated Gateway data directory")
    if (Path(cfg.directory) != state or not state.is_dir() or not os.access(state, os.W_OK)
            or state.resolve() != state or state.is_relative_to(root) or root.is_relative_to(state)):
        raise ValueError("Use the service's separate StateDirectory for Core")
    if any((state/name).is_symlink() for name in ("core.db", "core.db.lock", "inference.db")):
        raise ValueError("Do not link Core state to another instance")
    mode = env.get("LUNE_COMPANION_ONLY", "0")
    if mode not in ("0", "1"):
        raise ValueError("Unknown deployment mode")
    if mode == "1":
        if any((cfg.outreach, cfg.draft, cfg.mood, cfg.summary_targets, cfg.ccr_delivery,
                cfg.qq, cfg.wechat, cfg.telegram, cfg.huawei, cfg.asr, cfg.tools, cfg.include_portrait)):
            raise ValueError("Trial only supports foreground chat and local questions")
        for name in ("gateway.db", "gateway.db-shm", "gateway.db-wal", "upstreams.json",
                     "settings.json", "auto_prices.json"):
            file = data / name
            if file.is_symlink() or (file.exists() and (not file.is_file() or file.stat().st_nlink != 1)):
                raise ValueError("Do not link trial files to the running Gateway")
    keys = [env.get(key, "").strip() for key in ("GATEWAY_API_KEY", "ADMIN_PASSWORD", "ADMIN_SECRET_KEY")]
    if mode == "1":
        # There is no admin site or legacy API in this process.
        keys = [key for key in keys if key]
    keys += [cfg.phone_token.get_secret_value(), cfg.brain_token.get_secret_value()]
    if not all(keys) or len(set(keys)) != len(keys):
        raise ValueError("Set distinct gateway, admin, device and memory credentials")
    port = int(env.get("LUNE_PORT", "18765"))
    if not 1024 <= port <= 65535 or port == cfg.brain_loopback_port:
        raise ValueError("LUNE_PORT must be an independent unprivileged port")
    return port


def companion_host(root):
    """Initialize a private archive for usage queries without starting gateway.main."""
    from gateway import db
    if Path(db.__file__).resolve() != root / "gateway/db.py" or Path(db.DB_PATH) != root / "data/gateway.db":
        raise ValueError("Unexpected trial Gateway location")

    @asynccontextmanager
    async def lifespan(app):
        try:
            await db.init_db()
            yield
        finally:
            await db.close_db()

    return FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def application(*, model_transport=None):
    cfg = Settings.model_validate_json(Path(os.environ["CYNTHIA_CONFIG"]).read_bytes())
    root = Path.cwd()
    port = preflight(cfg, root, Path(os.environ["STATE_DIRECTORY"]), os.environ)
    if os.environ.get("LUNE_COMPANION_ONLY") == "1":
        return build(companion_host(root), cfg, model_transport=model_transport), port
    from gateway import main as host
    if Path(host.__file__).resolve() != root/"gateway/main.py":
        raise SystemExit("Unexpected Gateway module location")
    return build(host.app, cfg, model_transport=model_transport), port


def main():
    os.umask(0o077)
    if os.geteuid() == 0:
        raise SystemExit("Run as a dedicated unprivileged service user")
    app, port = application()
    uvicorn.run(app, host="127.0.0.1", port=port, workers=1,
                proxy_headers=True, forwarded_allow_ips="127.0.0.1", access_log=False,
                timeout_graceful_shutdown=35)


if __name__ == "__main__":
    main()
