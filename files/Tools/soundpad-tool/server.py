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

import io
import os
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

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
DEFAULT_VOICE = "dmitri"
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
def normalize_voice(voice: Optional[str]) -> str:
    v = (voice or "").lower()
    if any(k in v for k in ("irina", "svetlana", "female", "жен", "woman", "nova", "shimmer")):
        return "irina"
    return DEFAULT_VOICE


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
        [exe, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-acodec", "pcm_s16le", "-f", "wav", "pipe:1"],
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


def synthesize(text: str, voice: str, out_path: Path) -> tuple[bytes, str]:
    """Returns (wav_bytes, engine). Tries voice-server first, then local Piper."""
    errors = []
    try:
        data = tts_via_voice_server(text, voice)
        if is_wav(data):
            return data, "voice-server"
        errors.append("voice-server: ответ не WAV")
    except Exception as e:
        errors.append(f"voice-server: {type(e).__name__}: {e}")
    try:
        return tts_via_local_piper(text, voice, out_path), "piper-local"
    except Exception as e:
        errors.append(f"piper-local: {e}")
    raise HTTPException(status_code=502, detail="Не удалось озвучить текст. " + "; ".join(errors))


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
    voice: str = Field(DEFAULT_VOICE, description="Голос Piper: dmitri (мужской, по умолчанию) или irina (женский).")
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
        vs = httpx.get(VOICE_URL + "/health", timeout=3).status_code == 200
    except Exception:
        pass
    lp = local_piper_available()
    out["tts"] = {
        "voice_server": vs,
        "local_piper": lp,
        "available": vs or (lp["python"] and any(lp[k] for k in VOICES)),
        "voices": list(VOICES),
    }
    return out


@app.post(
    "/speak",
    operation_id="speak_to_soundpad",
    summary="Произнести текст через Soundpad",
    description="Озвучивает текст голосом Piper и проигрывает его через Soundpad. "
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
    voice = normalize_voice(req.voice)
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
        data, engine = synthesize(text, voice, target)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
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
            c.play(entry.index, req.speakers, req.mic)
        except HTTPException:
            raise
        except Exception as e:
            raise fail(e)
        return {
            "ok": True,
            "spoken_text": text,
            "voice": voice,
            "engine": engine,
            "duration_sec": wav_duration(data),
            "soundpad_index": entry.index,
            "speakers": req.speakers,
            "mic": req.mic,
            "previous_tts_removed": cleanup["removed"],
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
    try:
        c = client()
        ensure_alive(c)
        c.stop()
    except Exception as e:
        raise fail(e)
    return {"ok": True, "message": "Воспроизведение в Soundpad остановлено."}


if __name__ == "__main__":
    import uvicorn
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
