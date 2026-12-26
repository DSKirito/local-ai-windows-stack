from __future__ import annotations

import threading
import time

# Global PortAudio lock to prevent concurrent WASAPI/PortAudio stream open/close races
PA_LOCK = threading.RLock()

# Signals that TTS or chime is actively playing so the mic listener ignores self-audio
TTS_SPEAKING = threading.Event()
_last_tts_end: float = 0.0
_tts_time_lock = threading.Lock()


def mark_tts_end() -> None:
    global _last_tts_end
    with _tts_time_lock:
        _last_tts_end = time.monotonic()


def is_self_audio_active(tail_sec: float = 0.30) -> bool:
    if TTS_SPEAKING.is_set():
        return True
    with _tts_time_lock:
        return (time.monotonic() - _last_tts_end) < tail_sec
