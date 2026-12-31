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
            frames = audio.getnframes()
            if frames * 2 > len(raw) or len(audio.readframes(frames)) != frames * 2:
                raise InvalidAudio("Truncated WAV")
            return frames * 1000 // 16000
    except (wave.Error, EOFError, struct.error, RuntimeError) as exc:
        raise InvalidAudio("Bad WAV") from exc


def _ogg(raw):
    head = 27 + raw[26] if len(raw) > 27 and raw.startswith(b"OggS") else 0
    if not head or raw[head:head + 8] != b"OpusHead" or len(raw) < head + 19:
        raise InvalidAudio("Expected Ogg Opus")
    if raw[head + 9] != 1:
        raise InvalidAudio("Expected mono Opus")
    pre_skip = struct.unpack_from("<H", raw, head + 10)[0]
    pos = 0
    while pos < len(raw):
        if (pos + 27 > len(raw) or raw[pos:pos + 5] != b"OggS\x00" or
                raw[pos + 14:pos + 18] != raw[14:18]):
            raise InvalidAudio("Invalid Ogg stream")
        end = pos + 27 + raw[pos + 26]
        length = sum(raw[pos + 27:end])
        if end + length > len(raw):
            raise InvalidAudio("Truncated Ogg")
        granule = struct.unpack_from("<q", raw, pos + 6)[0]
        final = bool(raw[pos + 5] & 4)
        pos = end + length
        if final != (pos == len(raw)):
            raise InvalidAudio("Missing or early end of stream")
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


def _child(raw, bounds, name):
    for kind, lo, hi in _boxes(raw, *bounds):
        if kind == name:
            return lo, hi
    raise InvalidAudio("Missing MP4 audio box")


def _mp4(raw):
    root = (0, len(raw))
    _child(raw, root, b"ftyp")
    payload = _child(raw, root, b"mdat")
    movie = _child(raw, root, b"moov")
    tracks = [(lo, hi) for kind, lo, hi in _boxes(raw, *movie) if kind == b"trak"]
    if len(tracks) != 1 or payload[0] == payload[1]:
        raise InvalidAudio("Expected a single audio track")
    media = _child(raw, tracks[0], b"mdia")
    lo, hi = _child(raw, media, b"hdlr")
    if hi - lo < 12 or raw[lo + 8:lo + 12] != b"soun":
        raise InvalidAudio("Expected audio")
    table = _child(raw, _child(raw, media, b"minf"), b"stbl")
    lo, hi = _child(raw, table, b"stsd")
    _child(raw, (lo + 8, hi), b"mp4a")
    for kind, lo, hi in _boxes(raw, *movie):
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
