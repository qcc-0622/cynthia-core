"""Optional short-utterance providers. Only the server holds provider credentials."""
import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from cynthia.voice import Recognizer


class AsrSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    provider: Literal["hunyuan", "doubao"]
    key_id: SecretStr = Field(min_length=1)
    secret: SecretStr = Field(min_length=1)
    micros_per_minute: int = Field(ge=0, le=1000000000)


def _tencent_headers(config, body, timestamp):
    # TC3-HMAC-SHA256, Tencent Cloud API 3.0. Sign the exact bytes sent.
    host = "asr.tencentcloudapi.com"
    day = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
    scope = day + "/asr/tc3_request"
    content_type = "application/json; charset=utf-8"
    canonical = (f"POST\n/\n\ncontent-type:{content_type}\nhost:{host}\n\ncontent-type;host\n"
                 + hashlib.sha256(body).hexdigest())
    message = f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n" + hashlib.sha256(canonical.encode()).hexdigest()
    key = ("TC3" + config.secret.get_secret_value()).encode()
    for part in (day, "asr", "tc3_request"):
        key = hmac.digest(key, part.encode(), "sha256")
    signature = hmac.digest(key, message.encode(), "sha256").hex()
    auth = (f"TC3-HMAC-SHA256 Credential={config.key_id.get_secret_value()}/{scope}, "
            f"SignedHeaders=content-type;host, Signature={signature}")
    return {"Authorization": auth, "Content-Type": content_type, "X-TC-Action": "SentenceRecognition",
            "X-TC-Version": "2019-06-14", "X-TC-Timestamp": str(timestamp)}


def recognizer(config: AsrSettings | None, *, transport=None):
    if config is None:
        return None
    tencent = config.provider == "hunyuan"
    engine = "16k_zh" if tencent else "bigmodel"
    formats = {"audio/wav": "wav", "audio/ogg": "ogg-opus"}
    if tencent:
        formats["audio/mp4"] = "m4a"

    async def recognize(raw, kind):
        encoded = base64.b64encode(raw).decode("ascii")
        async with httpx.AsyncClient(transport=transport, timeout=29, trust_env=False) as client:
            if tencent:
                body = json.dumps({"ProjectId": 0, "SubServiceType": 2, "EngSerViceType": engine,
                                   "SourceType": 1, "VoiceFormat": formats[kind], "Data": encoded,
                                   "DataLen": len(raw)}, separators=(",", ":")).encode()
                response = await client.post("https://asr.tencentcloudapi.com/", content=body,
                                             headers=_tencent_headers(config, body, int(time.time())))
                result = response.raise_for_status().json()["Response"]
                if "Error" in result:
                    raise ValueError
                return result["Result"], result.get("AudioDuration")
            response = await client.post(
                "https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash",
                headers={"X-Api-App-Key": config.key_id.get_secret_value(),
                         "X-Api-Access-Key": config.secret.get_secret_value(),
                         "X-Api-Resource-Id": "volc.bigasr.auc_turbo",
                         "X-Api-Request-Id": uuid.uuid4().hex, "X-Api-Sequence": "-1"},
                json={"user": {"uid": "lune"}, "audio": {"data": encoded}, "request": {"model_name": engine}})
            response.raise_for_status()
            if response.headers.get("X-Api-Status-Code") != "20000000":
                raise ValueError
            result = response.json()
            return result["result"]["text"], result.get("audio_info", {}).get("duration")

    return Recognizer(config.provider, engine, tuple(formats), config.micros_per_minute, recognize)
