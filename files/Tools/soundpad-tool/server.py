"""
Soundpad TTS & Control - local OpenAPI tool server for Open WebUI.

Lets the model speak text through Soundpad (into the microphone line and/or speakers)
using the offline Russian Piper voices from Tools\\voice-server, and lets it list,
play and stop sounds that are already in the Soundpad library.

Listens on 0.0.0.0:8089. Auth is optional (no auth, or "Authorization: Bearer local"),
same as build-mcp (8086) and kompas-mcp (8088).

Environment variables (optional):
  SOUNDPAD_TOOL_PORT   - port (default: 8089)
  SOUNDPAD_VOICE_URL   - voice-server base URL (default: http://127.0.0.1:8087)
  SOUNDPAD_VOICE_DIR   - voice-server folder with .venv and voices (default: <this folder>\\..\\voice-server)
  SOUNDPAD_TTS_CACHE   - folder for generated WAV files (default: <this folder>\\tts_cache)
"""
from __future__ import annotations

import asyncio
import io
import math
import os
import re
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Optional

import httpx
import numpy as np
from scipy.signal import resample_poly
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

import atexit
from ears import EarsManager
from audio_mixer import VBCableMixer
from pa_lock import PA_LOCK
import queue as _queue

from soundpad_client import (
    SOUNDPAD_OFFLINE_HINT,
    Sound,
    SoundpadClient,
    SoundpadCommandError,
    SoundpadError,
    SoundpadOffline,
)

BASE = Path(__file__).resolve().parent
VOICE_DIR = Path(os.environ.get("SOUNDPAD_VOICE_DIR", str(BASE.parent / "voice-server")))
VOICE_URL = os.environ.get("SOUNDPAD_VOICE_URL", "http://127.0.0.1:8087").rstrip("/")
CACHE_DIR = Path(os.environ.get("SOUNDPAD_TTS_CACHE", str(BASE / "tts_cache")))
PORT = int(os.environ.get("SOUNDPAD_TOOL_PORT", "8089"))

VOICES = {
    "dmitri": "ru_RU-dmitri-medium.onnx",
    "irina": "ru_RU-irina-medium.onnx",
}
DEFAULT_VOICE = "eugene"
EDGE_VOICES = {
    "dmitri": "ru-RU-DmitryNeural",
    "irina": "ru-RU-SvetlanaNeural",
}
EDGE_TIMEOUT = float(os.environ.get("SOUNDPAD_EDGE_TIMEOUT", "40"))
SILERO_MODEL = Path(os.environ.get("SOUNDPAD_SILERO_MODEL", str(BASE / "models" / "v5_ru.pt")))
SILERO_THREADS = int(os.environ.get("SOUNDPAD_SILERO_THREADS", "6"))
SILERO_DEVICE = os.environ.get("SOUNDPAD_SILERO_DEVICE", "cpu")  # cpu is ~0.1 s per phrase on Ryzen 9; "cuda" optional
SILERO_SPEAKERS = ("eugene", "aidar", "xenia", "baya", "kseniya")
MAX_TEXT = 1500
TTS_PREFIX = "ai_tts_"
SLOTS = 4  # ai_tts_1.wav .. ai_tts_4.wav, reused in turn so the library never fills up

app = FastAPI(
    title="Soundpad TTS & Control",
    version="1.0.0",
    description=(
        "Озвучка текста через Soundpad и управление звуками Soundpad. "
        "speak_to_soundpad произносит текст голосом Piper прямо в микрофон Soundpad, "
        "чтобы собеседники в голосовом чате его услышали. "
        "list_soundpad_sounds показывает звуки из библиотеки Soundpad, "
        "play_soundpad_sound проигрывает звук из библиотеки, stop_soundpad останавливает воспроизведение."
    ),
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def optional_auth(request: Request, call_next):
    auth = request.headers.get("authorization")
    if auth:
        parts = auth.split(None, 1)
        token = parts[1].strip() if len(parts) == 2 else ""
        if token and token.lower() not in ("local", "none", "null", "undefined"):
            return JSONResponse(status_code=401, content={"detail": "Invalid API key. Use 'local' or no auth."})
    return await call_next(request)


# --------------------------------------------------------------------------
# TTS
# --------------------------------------------------------------------------
def resolve_voice(voice: Optional[str]) -> tuple[str, str, str]:
    """Returns (edge_voice_id, piper_voice_key, label).

    dmitry/dmitri -> ru-RU-DmitryNeural, svetlana/irina -> ru-RU-SvetlanaNeural.
    Any raw edge-tts voice id (e.g. en-US-AndrewNeural) is passed through.
    """
    raw = (voice or "").strip()
    v = raw.lower()
    if re.fullmatch(r"[a-z]{2,3}-[a-z]{2,}(-[a-z]+)?-[a-z]+neural", v):
        piper = "irina" if any(k in v for k in ("svetlana", "irina", "female")) else "dmitri"
        return raw, piper, raw
    if any(k in v for k in ("irina", "svetlana", "female", "жен", "woman", "nova", "shimmer")):
        return EDGE_VOICES["irina"], "irina", "svetlana"
    return EDGE_VOICES["dmitri"], "dmitri", "dmitry"


def normalize_voice(voice: Optional[str]) -> str:
    return resolve_voice(voice)[1]


def resolve_silero_speaker(voice: Optional[str]) -> str:
    """eugene (male, default), aidar (male), xenia / baya / kseniya (female)."""
    v = (voice or "").strip().lower()
    for sp in SILERO_SPEAKERS:
        if sp in v or (sp == "kseniya" and "ksenia" in v):
            return sp
    if any(k in v for k in ("irina", "svetlana", "female", "жен", "woman", "nova", "shimmer")):
        return "xenia"
    return "eugene"


_ONES_ORD_SKIP = None


def normalize_numbers_ru(text: str) -> str:
    """Silero skips digits, so write numbers as Russian words: '11' -> 'одиннадцать', '3,5' -> 'три запятая пять'."""
    try:
        from num2words import num2words
    except Exception:
        return text

    def dec(m):
        whole, frac = m.group(1), m.group(2)
        try:
            frac_words = " ".join(num2words(int(d), lang="ru") for d in frac) if frac.startswith("0") else num2words(int(frac), lang="ru")
            return f"{num2words(int(whole), lang='ru')} запятая {frac_words}"
        except Exception:
            return m.group(0)

    def integer(m):
        s = m.group(0)
        try:
            if len(s) > 15:
                return " ".join(num2words(int(d), lang="ru") for d in s)
            return num2words(int(s), lang="ru")
        except Exception:
            return s

    text = re.sub(r"(?<!\d)(\d+)[.,](\d+)(?!\d)", dec, text)
    text = re.sub(r"\d+", integer, text)
    text = text.replace("%", " процентов ")
    return re.sub(r"\s+", " ", text).strip()


def is_wav(data: bytes) -> bool:
    return len(data) > 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def wav_duration(data: bytes) -> Optional[float]:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            rate = w.getframerate()
            return round(w.getnframes() / rate, 2) if rate else None
    except Exception:
        return None


def voice_python() -> Optional[Path]:
    for p in (VOICE_DIR / ".venv" / "Scripts" / "python.exe", VOICE_DIR / ".venv" / "bin" / "python"):
        if p.exists():
            return p
    return None


def local_piper_available() -> dict:
    py = voice_python()
    return {k: (VOICE_DIR / "voices" / f).exists() for k, f in VOICES.items()} | {"python": py is not None}


def tts_via_voice_server(text: str, voice: str) -> bytes:
    r = httpx.post(
        VOICE_URL + "/v1/audio/speech",
        json={"model": "tts-1", "input": text, "voice": voice, "response_format": "wav"},
        headers={"Authorization": "Bearer local"},
        timeout=120,
        trust_env=False,  # Windows system proxy returns 502 for local addresses
    )
    r.raise_for_status()
    data = r.content
    if not is_wav(data):
        data = to_wav(data)
    return data


def to_wav(data: bytes) -> bytes:
    """Convert mp3/other audio from voice-server to PCM WAV with ffmpeg from Tools\\media."""
    ffmpeg = BASE.parent / "media" / "ffmpeg.exe"
    exe = str(ffmpeg) if ffmpeg.exists() else "ffmpeg"
    proc = subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-acodec", "pcm_s16le",
         "-ar", "48000", "-ac", "1", "-f", "wav", "pipe:1"],
        input=data, capture_output=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not is_wav(proc.stdout):
        raise RuntimeError("voice-server вернул не WAV, а конвертация через ffmpeg не удалась")
    return proc.stdout


PIPER_SCRIPT = r'''
import sys, wave
from piper_tts import PiperVoice
model, out = sys.argv[1], sys.argv[2]
text = sys.stdin.buffer.read().decode("utf-8")
v = PiperVoice.load(model)
with wave.open(out, "wb") as w:
    v.synthesize_wav(text, w)
'''


def tts_via_local_piper(text: str, voice: str, out_path: Path) -> bytes:
    py = voice_python()
    model = VOICE_DIR / "voices" / VOICES[voice]
    if py is None:
        raise RuntimeError(f"не найден Python в {VOICE_DIR / '.venv'}")
    if not model.exists():
        raise RuntimeError(f"не найден голос Piper {model}")
    proc = subprocess.run(
        [str(py), "-c", PIPER_SCRIPT, str(model), str(out_path)],
        input=text.encode("utf-8"), capture_output=True, timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not out_path.exists():
        raise RuntimeError("Piper: " + proc.stderr.decode("utf-8", "replace")[-300:])
    data = out_path.read_bytes()
    if not is_wav(data):
        raise RuntimeError("Piper создал повреждённый WAV")
    return data


_silero_model = None
_silero_lock = threading.RLock()


def silero_available() -> bool:
    if not SILERO_MODEL.exists():
        return False
    try:
        import torch  # noqa: F401
        return True
    except Exception:
        return False


def get_silero():
    global _silero_model
    with _silero_lock:
        if _silero_model is None:
            import torch
            torch.set_num_threads(SILERO_THREADS)
            model = torch.package.PackageImporter(str(SILERO_MODEL)).load_pickle("tts_models", "model")
            device = SILERO_DEVICE if (SILERO_DEVICE == "cpu" or torch.cuda.is_available()) else "cpu"
            model.to(torch.device(device))
            _silero_model = model
        return _silero_model


def tts_via_silero(text: str, speaker: str) -> bytes:
    import torch
    model = get_silero()
    spoken = normalize_numbers_ru(text)
    with _silero_lock:
        audio = model.apply_tts(text=spoken, speaker=speaker, sample_rate=48000,
                                put_accent=True, put_yo=True, put_stress_homo=True, put_yo_homo=True)
    pcm = (audio.detach().cpu().clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(pcm)
    data = buf.getvalue()
    if not is_wav(data) or len(data) < 1000:
        raise RuntimeError("Silero вернул пустой звук")
    return data


def edge_available() -> bool:
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def normalize_rate(rate: Optional[str]) -> str:
    r = (rate or "+0%").strip().replace(" ", "")
    if re.fullmatch(r"[+-]?\d{1,3}", r):
        r = ("+" if not r.startswith(("+", "-")) else "") + r + "%"
    if not re.fullmatch(r"[+-]\d{1,3}%", r):
        raise HTTPException(status_code=400, detail="rate должен быть вида '+0%', '-10%' или '+20%'.")
    return r


async def _edge_mp3(text: str, voice_id: str, rate: str) -> bytes:
    import edge_tts
    chunks = []
    async for ch in edge_tts.Communicate(text, voice_id, rate=rate).stream():
        if ch["type"] == "audio":
            chunks.append(ch["data"])
    if not chunks:
        raise RuntimeError("edge-tts вернул пустой ответ")
    return b"".join(chunks)


def tts_via_edge(text: str, voice_id: str, rate: str) -> bytes:
    mp3 = asyncio.run(asyncio.wait_for(_edge_mp3(text, voice_id, rate), timeout=EDGE_TIMEOUT))
    return to_wav(mp3)


def synthesize(text: str, voice: str, out_path: Path, rate: str = "+0%",
               engine: str = "auto") -> tuple[bytes, str, str]:
    """Returns (wav_bytes, engine_used, voice_used).

    auto: Silero v5 RU (local neural, natural intonation) -> edge-tts -> voice-server -> local Piper.
    silero: only Silero. edge: only edge-tts. piper: only offline Piper (voice-server, then local Piper).
    """
    edge_voice, piper_voice, label = resolve_voice(voice)
    silero_speaker = resolve_silero_speaker(voice)
    engine = (engine or "auto").strip().lower()
    if engine in ("local", "silero-local", "neural-local"):
        engine = "silero"
    if engine in ("edge-tts", "edge_tts", "neural", "microsoft"):
        engine = "edge"
    if engine in ("offline", "local", "voice-server", "piper-local"):
        engine = "piper"
    if engine not in ("auto", "silero", "edge", "piper"):
        raise HTTPException(status_code=400, detail="engine должен быть auto, silero, edge или piper.")
    errors = []
    if engine in ("auto", "silero"):
        try:
            return tts_via_silero(text, silero_speaker), "silero", silero_speaker
        except Exception as e:
            errors.append(f"silero: {type(e).__name__}: {e}")
            if engine == "silero":
                raise HTTPException(status_code=502, detail="Локальный нейроголос Silero недоступен. " + "; ".join(errors))
    if engine in ("auto", "edge"):
        try:
            return tts_via_edge(text, edge_voice, rate), "edge-tts", edge_voice
        except HTTPException:
            raise
        except Exception as e:
            errors.append(f"edge-tts: {type(e).__name__}: {e}")
            if engine == "edge":
                raise HTTPException(status_code=502, detail="edge-tts недоступен (нужен интернет). " + "; ".join(errors))
    try:
        data = tts_via_voice_server(text, piper_voice)
        if is_wav(data):
            return data, "voice-server", piper_voice
        errors.append("voice-server: ответ не WAV")
    except Exception as e:
        errors.append(f"voice-server: {type(e).__name__}: {e}")
    try:
        return tts_via_local_piper(text, piper_voice, out_path), "piper-local", piper_voice
    except Exception as e:
        errors.append(f"piper-local: {e}")
    raise HTTPException(status_code=502, detail="Не удалось озвучить текст. " + "; ".join(errors))


# --------------------------------------------------------------------------
# Direct real-time output (in-memory PCM -> default Windows output, no files)
# --------------------------------------------------------------------------
TMP_DIR = BASE / "tmp"
LIVE_TTS = TMP_DIR / "live_tts.wav"


class DirectPlayer:
    """Streams 16-bit PCM to the default output device in ~45 ms chunks; abortable instantly."""

    def __init__(self) -> None:
        self._abort = threading.Event()
        self._lock = threading.Lock()
        self._playing = False
        self.last_stop_latency_ms: Optional[float] = None
        self._stop_requested_at: Optional[float] = None

    def is_playing(self) -> bool:
        return self._playing

    def stop(self) -> None:
        self._stop_requested_at = time.perf_counter()
        self._abort.set()

    def play_wav(self, wav_bytes: bytes) -> dict:
        import pyaudiowpatch as pyaudio

        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            ch = w.getnchannels()
            sw = w.getsampwidth()
            rate = w.getframerate()
            pcm = w.readframes(w.getnframes())
        if sw != 2:
            raise RuntimeError(f"unsupported sample width {sw}")
        with self._lock:
            self._abort.clear()
            self._stop_requested_at = None
            self._playing = True
            with PA_LOCK:
                pa = pyaudio.PyAudio()
            stream = None
            interrupted = False
            try:
                out_dev = pa.get_default_output_device_info()
                frames_per_buffer = max(128, int(rate * 0.02))
                try:
                    with PA_LOCK:
                        stream = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, output=True,
                                         output_device_index=int(out_dev["index"]),
                                         frames_per_buffer=frames_per_buffer)
                except Exception:
                    # Device refuses this rate: resample to the device default rate.
                    dev_rate = int(round(float(out_dev.get("defaultSampleRate", 48000))))
                    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
                    if ch > 1:
                        arr = arr.reshape(-1, ch).mean(axis=1)
                        ch = 1
                    g = math.gcd(dev_rate, rate)
                    arr = resample_poly(arr, dev_rate // g, rate // g)
                    pcm = np.clip(arr, -32768, 32767).astype(np.int16).tobytes()
                    rate = dev_rate
                    frames_per_buffer = max(128, int(rate * 0.02))
                    with PA_LOCK:
                        stream = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, output=True,
                                         output_device_index=int(out_dev["index"]),
                                         frames_per_buffer=frames_per_buffer)
                step = frames_per_buffer * ch * 2
                for off in range(0, len(pcm), step):
                    if self._abort.is_set():
                        interrupted = True
                        break
                    stream.write(pcm[off:off + step])
                if self._abort.is_set():
                    interrupted = True
            finally:
                if stream is not None:
                    try:
                        with PA_LOCK:
                            if interrupted and hasattr(stream, "abort_stream"):
                                # Drop buffered audio immediately instead of draining it.
                                stream.abort_stream()
                            elif not interrupted:
                                stream.stop_stream()
                            stream.close()
                    except Exception:
                        pass
                try:
                    with PA_LOCK:
                        pa.terminate()
                except Exception:
                    pass
                self._playing = False
                if interrupted and self._stop_requested_at is not None:
                    self.last_stop_latency_ms = round((time.perf_counter() - self._stop_requested_at) * 1000, 1)
        return {"interrupted": interrupted, "device": out_dev.get("name")}


direct_player = DirectPlayer()


# --------------------------------------------------------------------------
# Soundpad helpers
# --------------------------------------------------------------------------
_client: Optional[SoundpadClient] = None
_lock = threading.RLock()
_slot = 0


def client() -> SoundpadClient:
    global _client
    if _client is None:
        _client = SoundpadClient()
    return _client


def norm_path(p: str) -> str:
    return p.replace("/", "\\").rstrip("\\").lower()


def is_tts_entry(s: Sound) -> bool:
    name = s.url.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    if not (name.startswith(TTS_PREFIX) and name.endswith(".wav")):
        return False
    parent = norm_path(s.url.replace("/", "\\").rsplit("\\", 1)[0]) if ("\\" in s.url or "/" in s.url) else ""
    return parent == norm_path(str(CACHE_DIR))


def fail(e: Exception) -> HTTPException:
    if isinstance(e, SoundpadOffline):
        detail = str(e) or SOUNDPAD_OFFLINE_HINT
        if "Запустите Soundpad" not in detail:
            detail = SOUNDPAD_OFFLINE_HINT
        return HTTPException(status_code=503, detail=detail)
    if isinstance(e, SoundpadCommandError):
        msg = f"Soundpad отклонил команду {e.command}: {e.response}"
        if "trial" in e.response.lower() or "пробн" in e.response.lower():
            msg += ". Добавление звуков через Remote Control работает только в полной версии Soundpad."
        return HTTPException(status_code=502, detail=msg)
    if isinstance(e, SoundpadError):
        return HTTPException(status_code=502, detail=str(e))
    return HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


def ensure_alive(c: SoundpadClient) -> None:
    if not c.is_alive():
        raise SoundpadOffline(SOUNDPAD_OFFLINE_HINT)


def wait_count_change(c: SoundpadClient, before: Optional[int], timeout: float = 5.0) -> None:
    if before is None:
        time.sleep(0.5)
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        now = c.sound_count()
        if now is not None and now != before:
            return
        time.sleep(0.1)


def find_by_path(sounds: list[Sound], path: Path) -> Optional[Sound]:
    want = norm_path(str(path))
    for s in sounds:
        if norm_path(s.url) == want:
            return s
    name = path.name.lower()
    for s in sounds:
        if s.url.replace("/", "\\").rsplit("\\", 1)[-1].lower() == name and is_tts_entry(s):
            return s
    return None


def remove_entry(c: SoundpadClient, target: Sound) -> bool:
    """Remove one of our temporary TTS entries from the Soundpad list (file on disk is kept).

    DoSelectIndex selects a ROW in the currently visible category, which usually equals the
    sound index, but not always. So after removal we check the list: if a foreign sound was
    removed, undo; if nothing changed, try the search filter, where our entry is the only row.
    """
    def snapshot() -> list[Sound]:
        return c.soundlist()

    def check(before: list[Sound]) -> str:
        after = snapshot()
        urls_before = [norm_path(s.url) for s in before]
        urls_after = [norm_path(s.url) for s in after]
        if norm_path(target.url) not in urls_after and len(after) == len(before) - 1:
            lost = list(urls_before)
            for u in urls_after:
                if u in lost:
                    lost.remove(u)
            if lost == [norm_path(target.url)]:
                return "removed"
        if len(after) < len(before):
            return "wrong"
        return "unchanged"

    before = snapshot()
    if norm_path(target.url) not in [norm_path(s.url) for s in before]:
        return True
    current = next(s for s in before if norm_path(s.url) == norm_path(target.url))

    try:
        c.select_row(current.index)
        c.remove_selected(False)
    except SoundpadCommandError:
        pass
    res = check(before)
    if res == "removed":
        return True
    if res == "wrong":
        try:
            c.undo()
        except SoundpadCommandError:
            pass
        return False

    # Fallback: filter the list with Soundpad search so our entry is row 1.
    try:
        c.search(target.url.replace("/", "\\").rsplit("\\", 1)[-1])
        time.sleep(0.2)
        c.select_row(1)
        c.remove_selected(False)
    except SoundpadCommandError:
        pass
    finally:
        try:
            c.reset_search()
        except SoundpadCommandError:
            pass
    if res == "unchanged":
        # Maybe DoSelectIndex counts rows from 0 in this view.
        try:
            c.search(target.url.replace("/", "\\").rsplit("\\", 1)[-1])
            time.sleep(0.2)
            c.select_row(0)
            c.remove_selected(False)
        except SoundpadCommandError:
            pass
        finally:
            try:
                c.reset_search()
            except SoundpadCommandError:
                pass
        res = check(before)
    res = check(before)
    if res == "wrong":
        try:
            c.undo()
        except SoundpadCommandError:
            pass
        return False
    return res == "removed"


def cleanup_tts_entries(c: SoundpadClient, keep: Optional[Path] = None) -> dict:
    removed, left = 0, 0
    keep_n = norm_path(str(keep)) if keep else None
    entries = [s for s in c.soundlist() if is_tts_entry(s)]
    for s in sorted(entries, key=lambda x: -x.index):
        if keep_n and norm_path(s.url) == keep_n:
            continue
        if remove_entry(c, s):
            removed += 1
        else:
            left += 1
    return {"removed": removed, "left": left}


def next_slot_path(c: SoundpadClient) -> Path:
    """Pick a slot file that is not currently in the Soundpad list (so a playing file is not overwritten)."""
    global _slot
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    used = {s.url.replace("/", "\\").rsplit("\\", 1)[-1].lower() for s in c.soundlist() if is_tts_entry(s)}
    for i in range(SLOTS):
        _slot = (_slot % SLOTS) + 1
        p = CACHE_DIR / f"{TTS_PREFIX}{_slot}.wav"
        if p.name.lower() not in used:
            return p
    _slot = (_slot % SLOTS) + 1
    return CACHE_DIR / f"{TTS_PREFIX}{_slot}.wav"


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------
class SpeakReq(BaseModel):
    text: str = Field(..., description="Текст, который нужно произнести, на русском или другом языке. Только слова, без пометок и эмодзи.")
    voice: str = Field(DEFAULT_VOICE, description="Голос: eugene (мужской, по умолчанию), aidar (мужской), xenia, baya или kseniya (женские). dmitry/dmitri означают eugene, svetlana/irina означают xenia. Для engine=edge можно указать голос edge-tts, например en-US-AndrewNeural.")
    rate: str = Field("+0%", description="Скорость речи: '+0%' обычная, '-10%' медленнее, '+20%' быстрее.")
    engine: str = Field("auto", description="auto - локальный нейроголос Silero с естественной интонацией (без интернета), при сбое запасные edge и Piper. silero - только Silero. edge - только облачный нейроголос Microsoft. piper - только офлайн Piper.")
    speakers: bool = Field(True, description="true - звук слышен пользователю в колонках/наушниках.")
    mic: bool = Field(True, description="true - звук передаётся в микрофон Soundpad, его слышат собеседники в голосовом чате.")


class PlayReq(BaseModel):
    index: Optional[int] = Field(None, description="Номер звука из list_soundpad_sounds (поле index). Если указан, query не нужен.")
    query: str = Field("", description="Часть названия звука, если номер неизвестен. Берётся первое совпадение.")
    speakers: bool = Field(True, description="true - проиграть в колонках/наушниках пользователя.")
    mic: bool = Field(True, description="true - передать звук в микрофон Soundpad.")


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------
@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok", "service": "soundpad-tool"}


@app.get(
    "/status",
    operation_id="soundpad_status",
    summary="Проверить Soundpad и озвучку",
    description="Показывает, запущен ли Soundpad и доступно ли его удалённое управление, что сейчас играет "
                "(PLAYING, STOPPED, PAUSED), и доступна ли озвучка Piper. Ничего не проигрывает.",
)
def status():
    out: dict = {"soundpad_connected": False, "play_status": None, "trial": None, "sounds": None}
    try:
        c = client()
        alive = c.is_alive()
        out["soundpad_connected"] = alive
        if alive:
            out["play_status"] = c.play_status()
            out["trial"] = c.is_trial()
            sounds = c.soundlist()
            out["sounds"] = len(sounds)
            out["tts_entries_in_list"] = sum(1 for s in sounds if is_tts_entry(s))
        else:
            out["hint"] = SOUNDPAD_OFFLINE_HINT
    except Exception as e:
        out["hint"] = str(e) if isinstance(e, SoundpadError) else SOUNDPAD_OFFLINE_HINT
    vs = False
    try:
        vs = httpx.get(VOICE_URL + "/health", timeout=3, trust_env=False).status_code == 200
    except Exception:
        pass
    lp = local_piper_available()
    edge = edge_available()
    sil = silero_available()
    out["tts"] = {
        "silero": sil,
        "silero_loaded": _silero_model is not None,
        "silero_voices": list(SILERO_SPEAKERS),
        "default_engine": "silero" if sil else ("edge-tts" if edge else "piper"),
        "edge_tts": edge,
        "edge_voices": {"dmitry": EDGE_VOICES["dmitri"], "svetlana": EDGE_VOICES["irina"]},
        "voice_server": vs,
        "local_piper": lp,
        "available": sil or edge or vs or (lp["python"] and any(lp[k] for k in VOICES)),
        "voices": list(VOICES),
    }
    return out


@app.post(
    "/speak",
    operation_id="speak_to_soundpad",
    summary="Произнести текст через Soundpad",
    description="Озвучивает текст локальным нейроголосом Silero с естественной интонацией (работает без интернета) и проигрывает его через Soundpad. "
                "По умолчанию звук идёт и в микрофон Soundpad (слышат собеседники в Discord/игре), и в колонки пользователя. "
                "Используй, когда пользователь просит сказать, произнести или озвучить что-то в Soundpad или в голосовой чат. "
                "В text передавай только то, что нужно произнести. Предыдущая временная озвучка удаляется из списка Soundpad, "
                "поэтому список не засоряется.",
)
def speak(req: SpeakReq):
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Пустой текст: передай в text то, что нужно произнести.")
    if len(text) > MAX_TEXT:
        raise HTTPException(status_code=400, detail=f"Слишком длинный текст ({len(text)} символов, максимум {MAX_TEXT}). Разбей на части.")
    if not req.speakers and not req.mic:
        raise HTTPException(status_code=400, detail="speakers и mic оба false: звук никуда не пойдёт. Включи хотя бы один.")
    voice_label = (req.voice or DEFAULT_VOICE).strip()
    rate = normalize_rate(req.rate)
    if _output_mode() == "direct":
        try:
            return _speak_direct(text, req.voice, req.speakers)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Ошибка прямой озвучки: {e}")
    try:
        return _speak_soundpad_single(text, req.voice, req.speakers, req.mic)
    except HTTPException:
        raise
    except Exception as e:
        raise fail(e)
    with _lock:
        c = client()
        try:
            ensure_alive(c)
        except Exception as e:
            raise fail(e)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            cleanup = cleanup_tts_entries(c)
            target = next_slot_path(c)
        except Exception as e:
            raise fail(e)
        t_tts = time.perf_counter()
        data, engine, voice_used = synthesize(text, req.voice, target, rate, req.engine)
        tts_ms = round((time.perf_counter() - t_tts) * 1000)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        t_sp = time.perf_counter()
        try:
            before = c.sound_count()
            c.add_sound(str(target))
            wait_count_change(c, before)
            entry = None
            for _ in range(20):
                entry = find_by_path(c.soundlist(), target)
                if entry:
                    break
                time.sleep(0.1)
            if entry is None:
                raise SoundpadError("Soundpad не добавил озвученный файл в список. Проверьте, что это полная версия Soundpad.")
            ears.notify_bot_speaking(wav_duration(data) or 3.0)
            c.play(entry.index, req.speakers, req.mic)
            soundpad_ms = round((time.perf_counter() - t_sp) * 1000)
        except HTTPException:
            raise
        except Exception as e:
            raise fail(e)
        return {
            "ok": True,
            "spoken_text": text,
            "voice": voice_used,
            "voice_requested": voice_label,
            "engine": engine,
            "rate": rate,
            "duration_sec": wav_duration(data),
            "soundpad_index": entry.index,
            "speakers": req.speakers,
            "mic": req.mic,
            "previous_tts_removed": cleanup["removed"],
            "tts_ms": tts_ms,
            "soundpad_ms": soundpad_ms,
            "message": "Текст отправлен в Soundpad и проигрывается.",
        }


@app.get(
    "/sounds",
    operation_id="list_soundpad_sounds",
    summary="Список звуков в Soundpad",
    description="Возвращает звуки из библиотеки Soundpad: index (номер для play_soundpad_sound), title и duration. "
                "search - необязательный фильтр по части названия без учёта регистра. Ничего не проигрывает.",
)
def sounds(search: str = Query("", description="Часть названия звука. Пусто - все звуки."),
           limit: int = Query(50, ge=1, le=500, description="Максимум звуков в ответе.")):
    try:
        c = client()
        ensure_alive(c)
        items = c.soundlist()
    except Exception as e:
        raise fail(e)
    q = (search or "").strip().lower()
    if q:
        items = [s for s in items if q in (s.title or "").lower() or q in s.url.lower()]
    total = len(items)
    return {"total": total, "returned": min(total, limit),
            "sounds": [{"index": s.index, "title": s.title, "duration": s.duration} for s in items[:limit]]}


@app.post(
    "/play",
    operation_id="play_soundpad_sound",
    summary="Проиграть звук из библиотеки Soundpad",
    description="Проигрывает звук, который уже есть в Soundpad, по номеру index или по части названия query. "
                "По умолчанию звук идёт в микрофон Soundpad и в колонки. Чтобы узнать номер, сначала вызови list_soundpad_sounds.",
)
def play(req: PlayReq):
    if req.index is None and not (req.query or "").strip():
        raise HTTPException(status_code=400, detail="Укажи index или query. Список звуков: list_soundpad_sounds.")
    if not req.speakers and not req.mic:
        raise HTTPException(status_code=400, detail="speakers и mic оба false: звук никуда не пойдёт.")
    try:
        c = client()
        ensure_alive(c)
        items = c.soundlist()
        chosen: Optional[Sound] = None
        if req.index is not None:
            chosen = next((s for s in items if s.index == req.index), None)
            if chosen is None:
                raise HTTPException(status_code=404, detail=f"В Soundpad нет звука с номером {req.index}.")
        else:
            q = req.query.strip().lower()
            matches = [s for s in items if q in (s.title or "").lower()]
            if not matches:
                raise HTTPException(status_code=404, detail=f"В Soundpad не найден звук по запросу '{req.query}'.")
            chosen = matches[0]
        c.play(chosen.index, req.speakers, req.mic)
    except HTTPException:
        raise
    except Exception as e:
        raise fail(e)
    return {"ok": True, "played": {"index": chosen.index, "title": chosen.title, "duration": chosen.duration},
            "speakers": req.speakers, "mic": req.mic,
            "other_matches": [s.title for s in matches[1:6]] if req.index is None else []}


@app.post(
    "/stop",
    operation_id="stop_soundpad",
    summary="Остановить воспроизведение в Soundpad",
    description="Останавливает звук или озвучку, которая сейчас играет в Soundpad.",
)
def stop():
    direct_player.stop()
    try:
        c = client()
        if c.is_alive():
            c.stop()
    except Exception as e:
        raise fail(e)
    return {"ok": True, "message": "Воспроизведение остановлено."}



# --------------------------------------------------------------------------
# Ears (WASAPI Loopback + Microphone STT & Autonomous Voice Bot)
# --------------------------------------------------------------------------
class EarsStartReq(BaseModel):
    source: str = Field("both", description="Что слушать: 'both' (звук системы/Discord + микрофон), 'system' (только звук системы/собеседников) или 'mic' (только микрофон).")
    auto_reply: bool = Field(True, description="true (по умолчанию) - бот сам слушает и отвечает голосом через Soundpad, без кнопки. false - только собирает контекст, без самостоятельных ответов.")
    reply_mode: str = Field("always", description="'always' (по умолчанию) - отвечать на каждую услышанную реплику, без кнопки и без триггер-слова. 'trigger' - отвечать только если прозвучало триггер-слово. Горячая клавиша Ctrl+Alt+F9 работает в обоих режимах.")
    trigger_words: Optional[list[str]] = Field(None, description="Необязательный список триггер-слов, используется только при reply_mode='trigger'.")
    voice: Optional[str] = Field(None, description="Необязательный голос Silero для автономных ответов (eugene, aidar, xenia, baya, kseniya).")


class EarsReplyReq(BaseModel):
    prompt: str = Field("", description="Необязательное указание или тема для ответа (можно оставить пустым, чтобы просто ответить на последнюю реплику из контекста).")
    seconds: int = Field(120, ge=5, le=600, description="За сколько последних секунд взять расшифровку разговора (по умолчанию 120).")
    voice: Optional[str] = Field(None, description="Необязательный голос для озвучки ответа.")


def _output_mode() -> str:
    mode = str(ears._config.get("output_mode", "vbcable") or "vbcable").strip().lower()
    return mode if mode in ("vbcable", "direct", "soundpad") else "vbcable"


vb_mixer = VBCableMixer()


def _sync_mixer(mode: Optional[str] = None) -> None:
    mode = mode or _output_mode()
    if mode == "vbcable":
        if not vb_mixer.status()["running"]:
            vb_mixer.start(ears_running_fn=lambda: bool(ears._running))
    else:
        if vb_mixer.status()["running"]:
            vb_mixer.stop()


def _wav_to_float(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        ch = w.getnchannels()
        rate = w.getframerate()
        pcm = w.readframes(w.getnframes())
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        a = a[: (len(a) // ch) * ch].reshape(-1, ch).mean(axis=1)
    return a, rate


class DirectQueuePlayer:
    """Sequential in-memory playback of streamed sentences to the default output; abortable."""

    def __init__(self) -> None:
        self._q: "_queue.Queue[Optional[bytes]]" = _queue.Queue()
        self._abort = threading.Event()
        self._busy = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_stop_latency_ms: Optional[float] = None
        self._stop_at: Optional[float] = None

    def _ensure(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="direct-queue", daemon=True)
            self._thread.start()

    def enqueue(self, wav_bytes: bytes) -> None:
        self._ensure()
        self._q.put(wav_bytes)

    def pending(self) -> bool:
        return self._busy.is_set() or not self._q.empty()

    def stop(self) -> None:
        self._stop_at = time.perf_counter()
        self._abort.set()
        try:
            while True:
                self._q.get_nowait()
        except _queue.Empty:
            pass
        direct_player.stop()

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                continue
            if self._abort.is_set():
                continue
            self._busy.set()
            try:
                direct_player.play_wav(item)
            except Exception:
                pass
            finally:
                self._busy.clear()
                if self._stop_at is not None and self._abort.is_set():
                    self.last_stop_latency_ms = round((time.perf_counter() - self._stop_at) * 1000, 1)
                    self._stop_at = None


direct_queue = DirectQueuePlayer()
_stream_sessions = {"n": 0}


def _stream_speak(action: str, session: Any = None, text: str = "", voice: str = DEFAULT_VOICE,
                  speakers: bool = True, gen_check=None, **_kw) -> dict:
    mode = _output_mode()
    if action == "begin":
        _stream_sessions["n"] += 1
        _stream_sessions["mixer_gen"] = vb_mixer.bot_generation()
        _stream_sessions["aborted"] = False
        direct_queue._abort.clear()
        return {"session": _stream_sessions["n"], "mode": mode}
    if action == "sentence":
        data, engine, voice_used = synthesize(text, voice, LIVE_TTS, "+0%", "auto")
        pcm, rate = _wav_to_float(data)
        dur = len(pcm) / float(rate)
        # extend "bot is speaking" window for echo suppression / barge-in detection
        pending = vb_mixer.bot_pending_seconds() if mode == "vbcable" else 0.0
        ears.notify_bot_speaking(pending + dur)
        if _stream_sessions.get("aborted"):
            return {"ok": True, "interrupted": True}
        if mode == "vbcable":
            if not vb_mixer.enqueue_bot(pcm, rate, gen=_stream_sessions.get("mixer_gen")):
                return {"ok": True, "interrupted": True}
        elif speakers:
            if direct_queue._abort.is_set():
                return {"ok": True, "interrupted": True}
            direct_queue.enqueue(data)
        return {"ok": True, "duration_sec": dur}
    if action == "wait":
        while True:
            if gen_check is not None and not gen_check():
                return {"interrupted": True}
            if mode == "vbcable":
                if not vb_mixer.bot_active():
                    return {"interrupted": False}
            else:
                if not direct_queue.pending():
                    return {"interrupted": False}
            if not ears._is_speaking() and gen_check is not None and not gen_check():
                return {"interrupted": True}
            time.sleep(0.01)
    if action == "abort":
        _stream_sessions["aborted"] = True
        if mode == "vbcable":
            vb_mixer.stop_bot()
        else:
            direct_queue.stop()
        return {"ok": True}
    return {"ok": False}


def _speak_direct(text: str, voice: str, speakers: bool = True) -> dict:
    """Silero -> in-memory WAV bytes -> default output device. No files, no Soundpad."""
    t_tts = time.perf_counter()
    data, engine, voice_used = synthesize(text, voice, LIVE_TTS, "+0%", "auto")
    tts_ms = round((time.perf_counter() - t_tts) * 1000)
    dur = wav_duration(data) or 3.0
    ears.notify_bot_speaking(dur)
    t_play = time.perf_counter()
    res = direct_player.play_wav(data) if speakers else {"interrupted": False, "device": None}
    play_ms = round((time.perf_counter() - t_play) * 1000)
    return {
        "ok": True,
        "spoken_text": text,
        "voice": voice_used,
        "engine": engine,
        "output_mode": "direct",
        "output_device": res.get("device"),
        "duration_sec": dur,
        "interrupted": bool(res.get("interrupted")),
        "tts_ms": tts_ms,
        "soundpad_ms": 0,
        "playback_ms": play_ms,
        "message": "Текст озвучен напрямую в устройство вывода (без Soundpad и без файлов).",
    }


def _speak_soundpad_single(text: str, voice: str, speakers: bool = True, mic: bool = True) -> dict:
    """Soundpad playback using ONE reusable file tmp\\live_tts.wav and one Soundpad entry."""
    with _lock:
        c = client()
        try:
            ensure_alive(c)
        except Exception as e:
            raise fail(e)
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        try:
            c.stop()
        except Exception:
            pass
        try:
            cleanup = cleanup_tts_entries(c)
            # Remove the previous live_tts entry so Soundpad reloads the new audio from disk.
            for s_ in [x for x in c.soundlist() if _is_live_entry(x)]:
                remove_entry(c, s_)
        except Exception as e:
            raise fail(e)
        t_tts = time.perf_counter()
        data, engine, voice_used = synthesize(text, voice, LIVE_TTS, "+0%", "auto")
        tts_ms = round((time.perf_counter() - t_tts) * 1000)
        tmp = LIVE_TTS.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, LIVE_TTS)
        t_sp = time.perf_counter()
        try:
            before = c.sound_count()
            c.add_sound(str(LIVE_TTS))
            wait_count_change(c, before)
            entry = None
            for _ in range(20):
                entry = next((x for x in c.soundlist() if _is_live_entry(x)), None)
                if entry:
                    break
                time.sleep(0.1)
            if entry is None:
                raise SoundpadError("Soundpad не добавил озвученный файл в список. Проверьте, что это полная версия Soundpad.")
            dur = wav_duration(data) or 3.0
            ears.notify_bot_speaking(dur)
            c.play(entry.index, speakers, mic)
            soundpad_ms = round((time.perf_counter() - t_sp) * 1000)
        except HTTPException:
            raise
        except Exception as e:
            raise fail(e)
        # Hold until playback ends or barge-in stops it, so interruptions are tracked.
        interrupted = False
        deadline = time.monotonic() + dur + 0.3
        while time.monotonic() < deadline:
            if not ears._is_speaking():
                interrupted = True
                break
            time.sleep(0.03)
        return {
            "ok": True,
            "spoken_text": text,
            "voice": voice_used,
            "engine": engine,
            "output_mode": "soundpad",
            "duration_sec": dur,
            "interrupted": interrupted,
            "soundpad_index": entry.index,
            "previous_tts_removed": cleanup["removed"],
            "tts_ms": tts_ms,
            "soundpad_ms": soundpad_ms,
        }


def _is_live_entry(s_: Sound) -> bool:
    return norm_path(s_.url) == norm_path(str(LIVE_TTS))


def _speak_for_ears(text: str, voice: str = DEFAULT_VOICE, speakers: bool = True, mic: bool = True) -> dict:
    mode = _output_mode()
    if mode == "soundpad":
        return _speak_soundpad_single(text, voice, speakers, mic)
    if mode == "vbcable":
        # Non-streamed single phrase (e.g. /speak) -> mixer, RAM only.
        t_tts = time.perf_counter()
        data, engine, voice_used = synthesize(text, voice, LIVE_TTS, "+0%", "auto")
        tts_ms = round((time.perf_counter() - t_tts) * 1000)
        pcm, rate = _wav_to_float(data)
        dur = len(pcm) / float(rate)
        ears.notify_bot_speaking(vb_mixer.bot_pending_seconds() + dur)
        vb_mixer.enqueue_bot(pcm, rate)
        interrupted = False
        while vb_mixer.bot_active():
            if not ears._is_speaking():
                interrupted = True
                break
            time.sleep(0.01)
        return {"ok": True, "spoken_text": text, "voice": voice_used, "engine": engine,
                "output_mode": "vbcable", "duration_sec": dur, "interrupted": interrupted,
                "tts_ms": tts_ms, "soundpad_ms": 0}
    return _speak_direct(text, voice, speakers)


def _stop_playback() -> None:
    _stream_sessions["aborted"] = True
    vb_mixer.stop_bot()
    direct_queue.stop()
    direct_player.stop()
    if _output_mode() == "soundpad":
        try:
            client().stop()
        except Exception:
            pass


ears = EarsManager(base_dir=BASE, speak_callback=_speak_for_ears)
ears.stop_callback = _stop_playback
ears.stream_speak_callback = _stream_speak
ears.mic_tap = vb_mixer.feed_mic
ears.output_mode_changed = _sync_mixer


def _pause_mixer_for_capture() -> None:
    # WASAPI loopback callbacks fail if WASAPI outputs were opened earlier by other threads,
    # so the mixer outputs are (re)opened only after the ears capture streams are open.
    if vb_mixer.status()["running"]:
        vb_mixer.stop()


ears.before_capture_start = _pause_mixer_for_capture
ears.after_capture_start = _sync_mixer


@app.post("/ears/interrupt", include_in_schema=False)
def ears_interrupt():
    t0 = time.perf_counter()
    mode = _output_mode()
    was_pending = vb_mixer.bot_pending_seconds() if mode == "vbcable" else None
    mic_before = vb_mixer.mic_blocks_written
    out = ears.interrupt("api")
    if mode == "vbcable":
        out["mixer_stop_latency_ms"] = vb_mixer.last_stop_latency_ms
        out["bot_pending_before_sec"] = round(was_pending or 0, 2)
        out["bot_pending_after_sec"] = round(vb_mixer.bot_pending_seconds(), 3)
        out["mic_blocks_written_total"] = vb_mixer.mic_blocks_written
        out["interrupt_total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    time.sleep(0.15)
    out["direct_stop_latency_ms"] = direct_player.last_stop_latency_ms
    return out
atexit.register(ears.stop)
atexit.register(vb_mixer.stop)


@app.post(
    "/ears/start",
    operation_id="start_listening",
    summary="Включить уши (прослушивание Discord/системы и микрофона)",
    description="Запускает фоновый захват звука через Windows WASAPI Loopback (собеседники в Discord/игре) и микрофон с локальным распознаванием речи faster-whisper. "
                "Расшифрованные реплики складываются в буфер контекста (см. get_heard_context). "
                "По умолчанию auto_reply=true и reply_mode='always': бот сам отвечает голосом на каждую услышанную реплику, кнопку и триггер-слово нажимать или произносить не нужно. "
                "reply_mode='trigger' оставляет ответ только на триггер-слово. Ctrl+Alt+F9 по-прежнему принудительно просит ответить.",
)
def ears_start(req: EarsStartReq = EarsStartReq()):
    try:
        return ears.start(
            source=req.source,
            auto_reply=req.auto_reply,
            trigger_words=req.trigger_words,
            voice=req.voice,
            reply_mode=req.reply_mode,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Не удалось запустить прослушивание: {e}")


@app.post(
    "/ears/stop",
    operation_id="stop_listening",
    summary="Выключить уши (остановить прослушивание)",
    description="Останавливает захват звука с WASAPI loopback и микрофона, снимает глобальную горячую клавишу и освобождает аудиоустройства.",
)
def ears_stop():
    return ears.stop()


@app.get(
    "/ears/context",
    operation_id="get_heard_context",
    summary="Получить расшифровку последних реплик из голосового чата",
    description="Возвращает последние распознанные реплики собеседников ([Собеседник]), пользователя ([Я]) и самого бота ([Бот]) за указанный интервал. "
                "Используй перед speak_to_soundpad, чтобы понять контекст разговора в Discord или игре.",
)
def ears_context(
    seconds: int = Query(120, ge=1, le=3600, description="За сколько последних секунд вернуть реплики (по умолчанию 120)."),
    limit: int = Query(30, ge=1, le=150, description="Максимум реплик (по умолчанию 30)."),
):
    return ears.get_context(seconds=seconds, limit=limit)


@app.get(
    "/ears/status",
    operation_id="ears_status",
    summary="Проверить статус ушей (прослушивания и голосового бота)",
    description="Показывает, включено ли прослушивание, какие аудиоустройства (loopback и микрофон) активны, включён ли автономный режим, триггер-слова и горячую клавишу.",
)
def ears_status():
    st = ears.status()
    st["mixer"] = vb_mixer.status()
    return st


@app.post(
    "/ears/reply_now",
    operation_id="reply_from_context",
    summary="Сгенерировать и произнести ответ по текущему контексту разговора",
    description="Берёт последние услышанные реплики из буфера, генерирует короткий разговорный ответ через локальную модель и сразу озвучивает его в Soundpad.",
)
def ears_reply_now(req: EarsReplyReq = EarsReplyReq()):
    try:
        return ears.reply_now(prompt=req.prompt, seconds=req.seconds, voice=req.voice, reason="manual")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка генерации/озвучки ответа: {e}")



@app.get("/", include_in_schema=False)
def chat_page():
    path = BASE / "chat_ui.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="chat_ui.html not found")
    return HTMLResponse(path.read_text(encoding="utf-8"))


class EarsChatReq(BaseModel):
    text: str = Field(..., description="Текст, который пользователь пишет боту в чате.")
    voice: Optional[str] = Field(None, description="Необязательный голос Silero.")
    speak: bool = Field(True, description="false - только сгенерировать ответ, без озвучки в Soundpad.")


@app.post("/ears/clear", include_in_schema=False)
def ears_clear():
    return ears.clear()


@app.post("/ears/chat", include_in_schema=False)
def ears_chat(req: EarsChatReq):
    try:
        return ears.chat(req.text, voice=req.voice, speak=req.speak)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка чата: {e}")


class EarsConfigReq(BaseModel):
    custom_context: Optional[str] = Field(None, description="Постоянный контекст / роль / стиль бота.")
    think_mode: Optional[bool] = Field(None, description="true - умный режим с размышлением (медленнее), false - быстрый ответ.")
    llm_url: Optional[str] = Field(None, description="Базовый URL OpenAI-совместимого API.")
    llm_model: Optional[str] = Field(None, description="ID модели.")
    llm_api_key: Optional[str] = Field(None, description="API-ключ. Пустое значение не стирает сохранённый ключ.")
    clear_api_key: Optional[bool] = Field(False, description="true - удалить сохранённый API-ключ.")
    voice: Optional[str] = Field(None)
    reply_mode: Optional[str] = Field(None, description="always | trigger | manual")
    context_seconds: Optional[int] = Field(None)
    context_limit: Optional[int] = Field(None)
    system_prompt: Optional[str] = Field(None)
    barge_in: Optional[bool] = Field(None, description="true - пользователя можно перебивать бота голосом.")
    output_mode: Optional[str] = Field(None, description="direct - напрямую в наушники без файлов; soundpad - через Soundpad в микрофон для Discord/игр.")


class EarsHintReq(BaseModel):
    text: str = Field(..., description="Идея или контекст для бота. Не озвучивается, учитывается в следующем ответе.")


class EarsTestLlmReq(BaseModel):
    llm_url: Optional[str] = None
    llm_model: Optional[str] = None
    llm_api_key: Optional[str] = None


class EarsPreviewReq(BaseModel):
    prompt: str = ""
    seconds: Optional[int] = None


def _dump(model: BaseModel) -> dict:
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_unset=True)
    return model.dict(exclude_unset=True)


@app.post("/ears/config", include_in_schema=False)
def ears_config(req: EarsConfigReq):
    try:
        return ears.update_config(_dump(req))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Не удалось сохранить настройки: {e}")


@app.post("/ears/context_settings", include_in_schema=False)
def ears_context_settings(req: EarsConfigReq):
    return ears_config(req)


@app.post("/ears/hint", include_in_schema=False)
def ears_hint(req: EarsHintReq):
    return ears.add_hint(req.text)


@app.post("/ears/hints/clear", include_in_schema=False)
def ears_hints_clear():
    return ears.clear_hints()


@app.post("/ears/test_llm", include_in_schema=False)
def ears_test_llm(req: EarsTestLlmReq = EarsTestLlmReq()):
    return ears.test_llm(llm_url=req.llm_url, llm_model=req.llm_model, llm_api_key=req.llm_api_key)


@app.post("/ears/preview", include_in_schema=False)
def ears_preview(req: EarsPreviewReq = EarsPreviewReq()):
    return ears.preview(prompt=req.prompt, seconds=req.seconds)


def _preload_voice_models() -> None:
    def _run() -> None:
        try:
            if silero_available():
                get_silero()
        except Exception:
            pass
        try:
            ears.preload()
        except Exception:
            pass
        try:
            _sync_mixer()
        except Exception:
            pass
    threading.Thread(target=_run, name="preload-voice-models", daemon=True).start()


_preload_voice_models()

if __name__ == "__main__":
    import uvicorn
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
