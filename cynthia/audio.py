"""Header-only checks for short uploaded audio. Nothing is decoded, written or logged."""

import io
import struct
import wave

TYPES = {"audio/ogg": "audio/ogg", "audio/opus": "audio/ogg",
         "audio/wav": "audio/wav", "audio/x-wav": "audio/wav", "audio/wave": "audio/wav",
         "audio/mp4": "audio/mp4", "audio/m4a": "audio/mp4", "audio/x-m4a": "audio/mp4"}
MAX_BYTES = 2 * 1024 * 1024
MAX_MS = 60_000
MIN_MS = 200


class InvalidAudio(ValueError):
    code = "invalid_audio"


class TooLong(InvalidAudio):
    code = "audio_too_long"


class TooShort(InvalidAudio):
    code = "audio_too_short"


def canonical(content_type: str) -> str | None:
    return TYPES.get(content_type.partition(";")[0].strip().lower())


def _wav(raw):
    try:
        with wave.open(io.BytesIO(raw)) as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
                raise InvalidAudio("Expected 16 kHz mono 16-bit PCM")
            return audio.getnframes() * 1000 // 16000
    except (wave.Error, EOFError, struct.error) as exc:
        raise InvalidAudio("Bad WAV") from exc


def _ogg(raw):
    head = 27 + raw[26] if len(raw) > 27 and raw.startswith(b"OggS") else 0
    if not head or raw[head:head + 8] != b"OpusHead" or len(raw) < head + 19:
        raise InvalidAudio("Expected Ogg Opus")
    pre_skip = struct.unpack_from("<H", raw, head + 10)[0]
    last = raw.rfind(b"OggS\x00")
    if last < 0 or last + 14 > len(raw):
        raise InvalidAudio("Truncated Ogg")
    granule = struct.unpack_from("<q", raw, last + 6)[0]
    if granule < pre_skip:
        raise InvalidAudio("No audio pages")
    return (granule - pre_skip) * 1000 // 48000


def _boxes(raw, start, end):
    while start + 8 <= end:
        size, kind = struct.unpack_from(">I4s", raw, start)
        header = 8
        if size == 1:
            if start + 16 > end:
                return
            size, header = struct.unpack_from(">Q", raw, start + 8)[0], 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            return
        yield kind, start + header, start + size
        start += size


def _mp4(raw):
    kinds = {kind: (lo, hi) for kind, lo, hi in _boxes(raw, 0, len(raw))}
    if b"ftyp" not in kinds or b"moov" not in kinds:
        raise InvalidAudio("Expected MP4 audio")
    for kind, lo, hi in _boxes(raw, *kinds[b"moov"]):
        if kind == b"mvhd" and hi - lo >= 32:
            if raw[lo] == 1:
                timescale, duration = struct.unpack_from(">IQ", raw, lo + 20)
            else:
                timescale, duration = struct.unpack_from(">II", raw, lo + 12)
            if not timescale:
                break
            return duration * 1000 // timescale
    raise InvalidAudio("Missing MP4 duration")


def probe(raw: bytes, kind: str) -> int:
    """Return the duration in milliseconds, or raise. kind is a canonical type."""
    if not raw:
        raise TooShort("Empty audio")
    duration = {"audio/wav": _wav, "audio/ogg": _ogg, "audio/mp4": _mp4}[kind](raw)
    if duration > MAX_MS:
        raise TooLong("Over 60 seconds")
    if duration < MIN_MS:
        raise TooShort("Under 0.2 seconds")
    return duration
