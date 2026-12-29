"""Run the loopback-only P1 mock with two locally configured test bindings."""

import os
from pathlib import Path

import uvicorn

from .api import create_app


def main():
    os.umask(0o077)
    phone = os.getenv("CYNTHIA_PHONE_TOKEN", "")
    second = os.getenv("CYNTHIA_SECOND_TOKEN", "")
    if phone == second or any(
        len(key) < 24 or not key.isascii() or not key.isprintable() or " " in key
        for key in (phone, second)
    ):
        raise SystemExit("Set two distinct local test tokens as described in README.md")
    app = create_app(
        Path("var/mock.sqlite3"), {phone: "phone", second: "telegram-sim"}, life_binding="phone"
    )
    uvicorn.run(app, host="127.0.0.1", port=8765, access_log=False,
                ws="none", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
