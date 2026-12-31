"""Display names and avatars. Synthetic images only."""

import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from PIL import Image

from cynthia.api import create_app

BINDINGS = {"owner-token": "phone", "other-token": "telegram"}
OWNER = {"Authorization": "Bearer owner-token"}
OTHER = {"Authorization": "Bearer other-token"}


def image_bytes(fmt="JPEG", size=(800, 600), mode="RGB", exif=True):
    image = Image.new(mode, size, (200, 30, 30, 128) if mode == "RGBA" else (200, 30, 30))
    out = io.BytesIO()
    options = {}
    if exif and fmt == "JPEG":
        data = Image.Exif()
        data[0x010F] = "SyntheticCam"  # Make
        data[0x0112] = 6  # Orientation: rotate 90° CW
        options["exif"] = data.tobytes()
    image.save(out, fmt, **options)
    return out.getvalue()


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "core.db"

    def client(self, **options):
        return TestClient(create_app(self.path, BINDINGS, **options))

    def test_defaults_and_bootstrap(self):
        with self.client() as client:
            profile = client.get("/v1/profile", headers=OTHER).json()
            self.assertEqual(profile["revision"], 0)
            self.assertEqual(profile["assistant"], {"name": "Cynthia", "is_default": True, "avatar": None})
            self.assertEqual(profile["user"], {"name": None, "is_default": True, "avatar": None})
            boot = client.get("/v1/bootstrap", headers=OWNER)
            self.assertEqual(boot.headers["cache-control"], "no-store")
            self.assertEqual(boot.json()["server_version"], "0.9.1")
            self.assertEqual(boot.json()["profile"], profile)
            snapshot = client.get("/v1/messages", headers=OWNER).json()
            self.assertEqual(snapshot["profile"], profile)
            self.assertEqual(client.get("/v1/profile").status_code, 401)

    def test_rename_with_revision_and_reset(self):
        with self.client(life_binding="phone") as client:
            body = {"revision": 0, "assistant": {"name": "  月  "}, "user": {"name": "小满"}}
            self.assertEqual(client.put("/v1/profile", headers=OTHER, json=body).status_code, 403)
            result = client.put("/v1/profile", headers=OWNER, json=body).json()
            self.assertEqual(result["revision"], 1)
            self.assertEqual(result["assistant"]["name"], "月")
            self.assertFalse(result["assistant"]["is_default"])
            self.assertEqual(result["user"]["name"], "小满")
            stale = client.put("/v1/profile", headers=OWNER, json=body)
            self.assertEqual((stale.status_code, stale.json()["code"]), (409, "profile_changed"))
            same = client.put("/v1/profile", headers=OWNER, json={"revision": 1, "user": {"name": "小满"}})
            self.assertEqual(same.json()["revision"], 1)
            reset = client.put("/v1/profile", headers=OWNER, json={"revision": 1, "assistant": {"name": None}})
            self.assertEqual(reset.json()["assistant"], {"name": "Cynthia", "is_default": True, "avatar": None})
            for name in ["", "   ", "a" * 33, "换\n行", "password=hunter2", 3]:
                response = client.put("/v1/profile", headers=OWNER,
                                      json={"revision": 2, "user": {"name": name}})
                self.assertEqual(response.status_code, 422, name)
            extra = client.put("/v1/profile", headers=OWNER, json={"revision": 2, "persona": "x"})
            self.assertEqual(extra.status_code, 422)

    def test_avatar_upload_reencodes_and_strips_metadata(self):
        with self.client(life_binding="phone") as client:
            raw = image_bytes()
            self.assertIn(b"SyntheticCam", raw)
            response = client.put("/v1/profile/assistant/avatar", headers={**OWNER, "Content-Type": "image/jpeg"},
                                  content=raw)
            self.assertEqual(response.status_code, 200, response.text)
            avatar = response.json()["assistant"]["avatar"]
            self.assertEqual((avatar["version"], avatar["size"], avatar["mime"]), (1, 512, "image/jpeg"))
            self.assertEqual(avatar["url"], "/v1/profile/assistant/avatar?v=1")
            self.assertEqual(response.json()["revision"], 1)
            served = client.get(avatar["url"], headers=OTHER)
            self.assertEqual(served.headers["content-type"], "image/jpeg")
            self.assertEqual(served.headers["etag"], '"a1"')
            self.assertNotIn(b"SyntheticCam", served.content)
            with Image.open(io.BytesIO(served.content)) as image:
                self.assertEqual(image.size, (512, 512))
                self.assertFalse(image.getexif())
            cached = client.get(avatar["url"], headers={**OTHER, "If-None-Match": '"a1"'})
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(client.get(avatar["url"]).status_code, 401)
            png = image_bytes("PNG", (100, 300), "RGBA")
            user = client.put("/v1/profile/user/avatar", headers={**OWNER, "Content-Type": "image/png"},
                              content=png).json()["user"]["avatar"]
            self.assertEqual(user["size"], 100)
            deleted = client.delete("/v1/profile/assistant/avatar", headers=OWNER).json()
            self.assertIsNone(deleted["assistant"]["avatar"])
            self.assertEqual(deleted["revision"], 3)
            again = client.delete("/v1/profile/assistant/avatar", headers=OWNER).json()
            self.assertEqual(again["revision"], 3)
            self.assertEqual(client.get("/v1/profile/assistant/avatar", headers=OWNER).status_code, 404)
            self.assertEqual(client.get("/v1/profile/nobody/avatar", headers=OWNER).status_code, 422)

    def test_avatar_rejections(self):
        with self.client(life_binding="phone") as client:
            def put(content, mime, headers=OWNER):
                return client.put("/v1/profile/user/avatar", headers={**headers, "Content-Type": mime},
                                  content=content)

            self.assertEqual(put(image_bytes(), "image/jpeg", OTHER).status_code, 403)
            cases = [
                (image_bytes(), "image/gif", 415, "unsupported_image_type"),
                (image_bytes("PNG"), "image/jpeg", 422, "invalid_image"),
                (b"not an image", "image/png", 422, "invalid_image"),
                (image_bytes(size=(40, 40)), "image/jpeg", 422, "invalid_image"),
                (b"\0" * (4 * 1024 * 1024 + 1), "image/jpeg", 413, "image_too_large"),
            ]
            for content, mime, status, code in cases:
                response = put(content, mime)
                self.assertEqual((response.status_code, response.json()["code"]), (status, code), mime)
            self.assertEqual(client.get("/v1/profile", headers=OWNER).json()["revision"], 0)

    def test_profile_event_is_live_only(self):
        with self.client() as client:
            client.put("/v1/profile", headers=OWNER, json={"revision": 0, "user": {"name": "小满"}})
            replay = client.get("/v1/events?follow=false", headers=OWNER).text
            self.assertNotIn("profile.updated", replay)


class LiveProfileEvent(unittest.IsolatedAsyncioTestCase):
    async def test_stream_pushes_profile_revision(self):
        import asyncio
        from types import SimpleNamespace
        from cynthia.api import stream
        from cynthia.store import Store
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "core.db")
            store.initialize()
            runtime = SimpleNamespace(profile_revision=0, active=None, attempt=None, preview=[],
                                      changed=asyncio.Event(), store=store)
            frames = stream(runtime, 0, store.event_page(0), runtime.changed, True)
            waiting = asyncio.ensure_future(anext(frames))
            await asyncio.sleep(0.05)
            runtime.profile_revision = 3
            signal, runtime.changed = runtime.changed, asyncio.Event()
            signal.set()
            frame = await asyncio.wait_for(waiting, 2)
            self.assertEqual(frame, 'event: profile.updated\ndata: {"revision":3}\n\n')
            await frames.aclose()


if __name__ == "__main__":
    unittest.main()
