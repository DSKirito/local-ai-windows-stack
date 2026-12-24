"""
Local OpenAI-compatible Russian voice server for Open WebUI.
  POST /v1/audio/transcriptions  - speech to text (faster-whisper 'small', CPU int8)
  POST /v1/audio/speech          - text to speech (Piper offline ru_RU voices, edge-tts fallback)
Listens on 0.0.0.0:8087. Auth is optional (no auth, or "Authorization: Bearer local").
Runs on the CPU only, so it never takes GPU VRAM away from the LLM.
"""
import asyncio
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

BASE = Path(__file__).resolve().parent
VOICES_DIR = BASE / "voices"
# This file lives in <AI root>/Tools/voice-server/server.py
MEDIA_DIR = Path(os.environ.get("VOICE_MEDIA_DIR", str(BASE.parent / "media")))
FFMPEG = str(MEDIA_DIR / "ffmpeg.exe") if (MEDIA_DIR / "ffmpeg.exe").exists() else (shutil.which("ffmpeg") or "ffmpeg")
WHISPER_MODEL_SIZE = os.environ.get("VOICE_WHISPER_MODEL", "small")

PIPER_VOICES = {
    "dmitri": VOICES_DIR / "ru_RU-dmitri-medium.onnx",
    "irina": VOICES_DIR / "ru_RU-irina-medium.onnx",
}
EDGE_VOICES = {
    "dmitri": "ru-RU-DmitryNeural",
    "irina": "ru-RU-SvetlanaNeural",
}
DEFAULT_VOICE = "dmitri"

app = FastAPI(title="Local Russian Voice Server", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def optional_auth(request: Request, call_next):
    auth = request.headers.get("authorization")
    if auth:
        parts = auth.split(None, 1)
        token = parts[1].strip() if len(parts) == 2 else ""
        if token and token.lower() not in ("local", "none", "null", "undefined"):
            return JSONResponse(status_code=401, content={"detail": "Invalid API key. Use 'local' or no auth."})
    return await call_next(request)


# ---------------- STT ----------------

_whisper = None
_whisper_lock = threading.Lock()


def get_whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            _whisper = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
        return _whisper


def transcribe_bytes(data: bytes, suffix: str, language: Optional[str]):
    with tempfile.NamedTemporaryFile(suffix=suffix or ".wav", delete=False) as f:
        f.write(data)
        tmp = f.name
    try:
        model = get_whisper()
        segments, info = model.transcribe(tmp, language=language, vad_filter=True, beam_size=5)
        text = " ".join(s.text.strip() for s in segments).strip()
        return text, info
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok", "stt": f"faster-whisper {WHISPER_MODEL_SIZE} (cpu, int8)",
            "tts_piper": {k: v.exists() for k, v in PIPER_VOICES.items()}}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [
        {"id": "whisper-1", "object": "model", "owned_by": "local"},
        {"id": "tts-1", "object": "model", "owned_by": "local"},
    ]}


@app.post("/v1/audio/transcriptions")
async def transcriptions(
    file: UploadFile = File(...),
    model: Optional[str] = Form(None),
    language: Optional[str] = Form(None),
    response_format: Optional[str] = Form(None),
    prompt: Optional[str] = Form(None),
    temperature: Optional[str] = Form(None),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    lang = (language or "").strip().lower()
    if lang in ("", "auto", "none"):
        lang = "ru" if language is None else None
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    started = time.time()
    try:
        text, info = await asyncio.to_thread(transcribe_bytes, data, suffix, lang)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {type(e).__name__}: {e}")
    if (response_format or "json").lower() == "text":
        return Response(content=text, media_type="text/plain; charset=utf-8")
    if (response_format or "").lower() in ("verbose_json",):
        return {"text": text, "language": info.language, "duration": info.duration}
    print(f"[stt] {len(data)} bytes, lang={lang}, {time.time() - started:.1f}s -> {text[:80]!r}", flush=True)
    return {"text": text}


# ---------------- TTS ----------------

_piper_cache: dict = {}
_piper_lock = threading.Lock()


def pick_voice(voice: Optional[str], model: Optional[str]) -> str:
    v = f"{voice or ''} {model or ''}".lower()
    if any(k in v for k in ("irina", "svetlana", "female", "nova", "shimmer", "woman")):
        return "irina"
    return DEFAULT_VOICE


def piper_wav(text: str, voice_key: str) -> bytes:
    from piper_tts import PiperVoice
    with _piper_lock:
        if voice_key not in _piper_cache:
            path = PIPER_VOICES[voice_key]
            if not path.exists():
                raise FileNotFoundError(str(path))
            _piper_cache[voice_key] = PiperVoice.load(str(path))
        v = _piper_cache[voice_key]
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            v.synthesize_wav(text, w)
        return buf.getvalue()


async def edge_mp3(text: str, voice_key: str) -> bytes:
    import edge_tts
    communicate = edge_tts.Communicate(text, EDGE_VOICES[voice_key])
    chunks = []
    async for ch in communicate.stream():
        if ch["type"] == "audio":
            chunks.append(ch["data"])
    if not chunks:
        raise RuntimeError("edge-tts returned no audio")
    return b"".join(chunks)


def ffmpeg_convert(data: bytes, out_fmt: str) -> bytes:
    args = {
        "mp3": ["-f", "mp3", "-codec:a", "libmp3lame", "-q:a", "3"],
        "opus": ["-f", "ogg", "-codec:a", "libopus"],
        "aac": ["-f", "adts", "-codec:a", "aac"],
        "flac": ["-f", "flac"],
        "wav": ["-f", "wav"],
        "pcm": ["-f", "s16le", "-ar", "24000", "-ac", "1"],
    }[out_fmt]
    proc = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", *args, "pipe:1"],
                          input=data, capture_output=True, timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("ffmpeg failed: " + proc.stderr.decode("utf-8", "replace")[:300])
    return proc.stdout


MIME = {"mp3": "audio/mpeg", "opus": "audio/ogg", "aac": "audio/aac", "flac": "audio/flac",
        "wav": "audio/wav", "pcm": "audio/pcm"}


class SpeechReq(BaseModel):
    model: Optional[str] = "tts-1"
    input: str
    voice: Optional[str] = None
    response_format: Optional[str] = "mp3"
    speed: Optional[float] = 1.0


@app.post("/v1/audio/speech")
async def speech(req: SpeechReq):
    text = (req.input or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="'input' is empty.")
    fmt = (req.response_format or "mp3").lower()
    if fmt not in MIME:
        fmt = "mp3"
    voice_key = pick_voice(req.voice, req.model)
    engine = "piper"
    try:
        audio = await asyncio.to_thread(piper_wav, text, voice_key)
        src_fmt = "wav"
    except Exception as e:
        print(f"[tts] piper failed ({type(e).__name__}: {e}); falling back to edge-tts", flush=True)
        engine = "edge-tts"
        try:
            audio = await edge_mp3(text, voice_key)
            src_fmt = "mp3"
        except Exception as e2:
            raise HTTPException(status_code=500, detail=f"TTS failed: piper: {e}; edge-tts: {e2}")
    if fmt != src_fmt:
        try:
            audio = await asyncio.to_thread(ffmpeg_convert, audio, fmt)
        except Exception as e:
            if src_fmt == "wav":
                fmt, audio = "wav", audio
            else:
                raise HTTPException(status_code=500, detail=f"Audio conversion failed: {e}")
    print(f"[tts] {engine} {voice_key} {fmt} {len(audio)} bytes, {len(text)} chars", flush=True)
    return Response(content=audio, media_type=MIME[fmt], headers={"X-TTS-Engine": engine, "X-TTS-Voice": voice_key})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("VOICE_PORT", "8087")), log_level="info")
