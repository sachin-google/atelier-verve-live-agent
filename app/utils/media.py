"""Avatar image and voice WAV normalization plus ephemeral in-memory media cache.

User-uploaded custom avatars and voice samples are strictly session-scoped and
kept in a bounded, TTL-evicted in-memory cache—never written into
``frontend/assets/`` or committed to the repository.
"""

from __future__ import annotations

import io
import subprocess
import time
import uuid
import wave
from collections import OrderedDict
from dataclasses import dataclass

from PIL import Image

MAX_AVATAR_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_INPUT_BYTES = 15 * 1024 * 1024
PORTRAIT_SIZE = (704, 1280)
LANDSCAPE_SIZE = (1280, 704)


def normalize_avatar_png_bytes(
    raw_bytes: bytes,
    *,
    landscape: bool = False,
) -> tuple[bytes, tuple[int, int]]:
    """Normalizes an image to an exact 704x1280 (or 1280x704) RGB PNG under 5 MB."""
    if not raw_bytes or len(raw_bytes) > MAX_UPLOAD_INPUT_BYTES:
        raise ValueError("Avatar image must be non-empty and under 15 MB.")
    target_w, target_h = LANDSCAPE_SIZE if landscape else PORTRAIT_SIZE
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        target_ratio = target_w / target_h
        src_w, src_h = rgb.size
        src_ratio = src_w / src_h
        if abs(src_ratio - target_ratio) > 0.01:
            if src_ratio > target_ratio:
                new_w = int(src_h * target_ratio)
                left = (src_w - new_w) // 2
                rgb = rgb.crop((left, 0, left + new_w, src_h))
            else:
                new_h = int(src_w / target_ratio)
                top = max(0, int((src_h - new_h) * 0.35))
                rgb = rgb.crop((0, top, src_w, top + new_h))
        resized = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="PNG", optimize=True)
        out = buf.getvalue()
    if len(out) >= MAX_AVATAR_BYTES:
        raise ValueError("Normalized PNG exceeds the 5 MB Live Avatar limit.")
    return out, (target_w, target_h)


def normalize_voice_wav_bytes(raw_bytes: bytes) -> tuple[bytes, float]:
    """Converts audio to 24 kHz 16-bit mono PCM WAV with a canonical 44-byte header."""
    if not raw_bytes or len(raw_bytes) > MAX_UPLOAD_INPUT_BYTES:
        raise ValueError("Voice sample must be non-empty and under 15 MB.")
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            "pipe:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-t",
            "20",
            "pipe:1",
        ],
        input=raw_bytes,
        capture_output=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError(
            "Could not decode audio sample. Upload a valid WAV, MP3, M4A, OGG, or WebM clip."
        )
    pcm_bytes = proc.stdout
    wav_io = io.BytesIO()
    with wave.open(wav_io, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(pcm_bytes)
    wav_bytes = wav_io.getvalue()
    duration_sec = round(len(pcm_bytes) / (24000 * 2), 1)
    return wav_bytes, duration_sec


@dataclass(frozen=True)
class CachedMedia:
    """Ephemeral, in-memory normalized avatar or voice upload."""

    media_id: str
    kind: str  # "avatar" | "voice"
    mime_type: str
    data: bytes
    expires_at: float


class EphemeralMediaCache:
    """Bounded, TTL-evicted in-memory cache for session-scoped custom uploads."""

    def __init__(self, *, ttl_seconds: int = 3600, max_entries: int = 32) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._items: OrderedDict[str, CachedMedia] = OrderedDict()

    def _evict_expired(self, now: float) -> None:
        expired = [k for k, v in self._items.items() if v.expires_at <= now]
        for key in expired:
            self._items.pop(key, None)

    def put(self, *, kind: str, mime_type: str, data: bytes) -> str:
        now = time.time()
        self._evict_expired(now)
        while len(self._items) >= self.max_entries:
            self._items.popitem(last=False)
        media_id = f"{kind}-{uuid.uuid4().hex[:16]}"
        self._items[media_id] = CachedMedia(
            media_id=media_id,
            kind=kind,
            mime_type=mime_type,
            data=data,
            expires_at=now + self.ttl_seconds,
        )
        return media_id

    def get(self, media_id: str, *, expected_kind: str) -> CachedMedia | None:
        now = time.time()
        self._evict_expired(now)
        item = self._items.get(media_id)
        if item is None or item.kind != expected_kind:
            return None
        self._items.move_to_end(media_id)
        return item
