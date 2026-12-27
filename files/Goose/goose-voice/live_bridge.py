import base64
import ctypes
import io
import json
import logging
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import urllib.request
import sys
import threading
import time
import wave
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
# Next to the script in production; the sandbox copy falls back to the real (read-only) folder.
DATA_DIR = BASE_DIR if (BASE_DIR / "voices").is_dir() else Path(r"C:\AI\goose-voice")
VOICES_DIR = DATA_DIR / "voices"
SETTINGS_PATH = Path(os.environ.get("GOOSE_VOICE_SETTINGS") or DATA_DIR / "voice_settings.json")
DEFAULT_PIPER_STEM = "ru_RU-dmitri-medium"
MIN_SPEED, MAX_SPEED = 0.5, 2.0
WHISPER_MODEL_NAME = os.environ.get("GOOSE_VOICE_WHISPER_MODEL", "small")
HOST = "127.0.0.1"
PORT = int(os.environ.get("GOOSE_LIVE_BRIDGE_PORT", "18765"))
LOG_PATH = BASE_DIR / "live_bridge.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8")],
)
log = logging.getLogger("live_bridge")

_piper_lock = threading.Lock()
_whisper_lock = threading.Lock()
_settings_lock = threading.RLock()
_piper_voices = {}  # onnx path -> PiperVoice, most recently used last
MAX_LOADED_PIPER = 2
_whisper_model = None

_HALLUCINATION_RE = re.compile(
    r"^(?:субтитры\s+сделал|редактор\s+субтитров|продолжение\s+следует|спасибо\s+за\s+просмотр|подписывайтесь\s+на\s+канал|thank\s+you\s+for\s+watching|thanks\s+for\s+watching)[\s\S]*$",
    re.IGNORECASE,
)


class VoiceError(ValueError):
    """Bad voice/speed in a request (reported to the client as HTTP 400)."""


def _piper_voice_entry(onnx: Path) -> dict | None:
    cfg_path = Path(str(onnx) + ".json")
    if not cfg_path.exists():
        log.warning("Skipping %s: %s is missing", onnx.name, cfg_path.name)
        return None
    parts = onnx.stem.split("-")
    lang = parts[0]
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        lang = (cfg.get("language") or {}).get("code") or lang
    except Exception as e:
        log.warning("Cannot read %s: %s", cfg_path.name, e)
    name = onnx.stem
    if len(parts) >= 3:
        name = f"{parts[1].replace('_', ' ').title()} ({'-'.join(parts[2:])})"
    return {"id": f"piper:{onnx.stem}", "name": name, "engine": "piper", "lang": lang.replace("_", "-")}


def list_piper_voices() -> list[dict]:
    if not VOICES_DIR.is_dir():
        return []
    return [v for v in map(_piper_voice_entry, sorted(VOICES_DIR.glob("*.onnx"))) if v]


# Text only ever reaches PowerShell as base64 JSON on stdin, never as part of the script.
_SAPI_PROLOG = (
    "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"
    "Add-Type -AssemblyName System.Speech;"
    "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
)
_SAPI_LIST = _SAPI_PROLOG + (
    "$v=@($s.GetInstalledVoices()|Where-Object{$_.Enabled}|ForEach-Object{"
    "@{name=$_.VoiceInfo.Name;lang=$_.VoiceInfo.Culture.Name}});"
    "$j=ConvertTo-Json -InputObject $v -Compress;"
    "[Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($j)))"
)
_SAPI_SPEAK = _SAPI_PROLOG + (
    "$r=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::In.ReadToEnd().Trim()))|ConvertFrom-Json;"
    "$s.SelectVoice($r.voice);$s.Rate=[int]$r.rate;"
    "$m=New-Object IO.MemoryStream;$s.SetOutputToWaveStream($m);$s.Speak($r.text);$s.SetOutputToNull();"
    "[Console]::Out.Write([Convert]::ToBase64String($m.ToArray()))"
)
_POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
_SAPI_LIST_TTL = 300
_sapi_lock = threading.Lock()
_sapi_cache = {"at": 0.0, "voices": None}


def _run_powershell(script: str, stdin: bytes = b"", timeout: float = 60) -> bytes:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    res = subprocess.run(
        [str(_POWERSHELL), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        input=stdin,
        capture_output=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    if res.returncode != 0:
        raise RuntimeError("PowerShell failed: " + res.stderr.decode("utf-8", "replace").strip()[:500])
    return base64.b64decode(res.stdout.strip())


def list_sapi_voices() -> list[dict]:
    with _sapi_lock:
        if _sapi_cache["voices"] is not None and time.monotonic() - _sapi_cache["at"] < _SAPI_LIST_TTL:
            return list(_sapi_cache["voices"])
        try:
            found = json.loads(_run_powershell(_SAPI_LIST, timeout=20).decode("utf-8"))
        except Exception as e:
            log.warning("Cannot list Windows voices: %s", e)
            return list(_sapi_cache["voices"] or [])
        voices = [
            {"id": f"sapi:{v['name']}", "name": v["name"], "engine": "sapi", "lang": v.get("lang") or ""}
            for v in found
        ]
        voices.sort(key=lambda v: (not v["lang"].lower().startswith("ru"), v["name"]))
        _sapi_cache.update(at=time.monotonic(), voices=voices)
        return list(voices)


def list_voices() -> list[dict]:
    return list_piper_voices() + list_sapi_voices()


def find_voice(wanted, voices: list[dict]) -> dict:
    """Accept a voice id, or its plain name / .onnx file name."""
    key = str(wanted or "").strip()
    for v in voices:
        bare = v["id"].split(":", 1)[1]
        if key and key in (v["id"], v["name"], bare, bare + ".onnx"):
            return v
    raise VoiceError(f"unknown voice: {key!r}")


def parse_speed(value) -> float:
    if isinstance(value, bool):
        raise VoiceError("speed must be a number")
    try:
        speed = float(value)
    except (TypeError, ValueError):
        raise VoiceError("speed must be a number") from None
    if not math.isfinite(speed) or not MIN_SPEED <= speed <= MAX_SPEED:
        raise VoiceError(f"speed must be between {MIN_SPEED} and {MAX_SPEED}")
    return round(speed, 2)


def _load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning("Ignoring unreadable %s: %s", SETTINGS_PATH, e)
        return {}


def _save_settings(data: dict) -> None:
    tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)


def voice_state(voices: list[dict] | None = None) -> dict:
    voices = list_voices() if voices is None else voices
    with _settings_lock:
        saved = _load_settings()
    try:
        speed = parse_speed(saved.get("speed", 1.0))
    except VoiceError:
        speed = 1.0
    current = None
    # A saved voice can disappear (file removed), so fall back instead of failing.
    for candidate in (saved.get("voice"), f"piper:{DEFAULT_PIPER_STEM}"):
        try:
            current = find_voice(candidate, voices)["id"]
            break
        except VoiceError:
            continue
    if current is None and voices:
        current = voices[0]["id"]
    return {"voices": voices, "current_voice": current, "speed": speed}


def select_voice(payload: dict) -> dict:
    voices = list_voices()
    with _settings_lock:
        state = voice_state(voices)
        if payload.get("voice") is None and payload.get("speed") is None:
            raise VoiceError("voice or speed is required")
        if payload.get("voice") is not None:
            state["current_voice"] = find_voice(payload["voice"], voices)["id"]
        if payload.get("speed") is not None:
            state["speed"] = parse_speed(payload["speed"])
        saved = _load_settings()
        saved.update(voice=state["current_voice"], speed=state["speed"])
        _save_settings(saved)
    log.info("Voice settings: %s, speed %.2f", state["current_voice"], state["speed"])
    return state


def _get_piper_locked(onnx: Path):
    key = str(onnx)
    voice = _piper_voices.pop(key, None)
    if voice is None:
        from piper_tts.voice import PiperVoice
        if not onnx.exists():
            raise FileNotFoundError(f"Piper voice model not found: {onnx}")
        t0 = time.time()
        voice = PiperVoice.load(key)
        log.info("Loaded Piper voice %s in %.2fs", onnx.name, time.time() - t0)
        while len(_piper_voices) >= MAX_LOADED_PIPER:
            _piper_voices.pop(next(iter(_piper_voices)))
    _piper_voices[key] = voice
    return voice


def _piper_path(voice_id: str) -> Path:
    return VOICES_DIR / (voice_id.split(":", 1)[1] + ".onnx")


def synth_piper(text: str, voice_id: str, speed: float) -> bytes:
    from piper_tts.config import SynthesisConfig
    buf = io.BytesIO()
    with _piper_lock:
        voice = _get_piper_locked(_piper_path(voice_id))
        # length_scale stretches phonemes, so faster speech means a smaller value.
        syn = SynthesisConfig(length_scale=voice.config.length_scale / speed)
        with wave.open(buf, "wb") as wf:
            voice.synthesize_wav(text, wf, syn_config=syn)
    return buf.getvalue()


def synth_sapi(text: str, voice_id: str, speed: float) -> bytes:
    # SAPI rate is -10..10 on a logarithmic scale where +10 is three times faster.
    rate = max(-10, min(10, round(10 * math.log(speed, 3))))
    req = json.dumps({"voice": voice_id.split(":", 1)[1], "rate": rate, "text": text})
    return _run_powershell(_SAPI_SPEAK, base64.b64encode(req.encode("utf-8")))


def synthesize(text: str, voice=None, speed=None) -> tuple[bytes, str, float]:
    state = voice_state()
    voice_id = state["current_voice"] if voice is None else find_voice(voice, state["voices"])["id"]
    if voice_id is None:
        raise RuntimeError("no local voices installed")
    speed = state["speed"] if speed is None else parse_speed(speed)
    engine = synth_piper if voice_id.startswith("piper:") else synth_sapi
    wav = engine(text, voice_id, speed)
    if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE" or len(wav) <= 44:
        raise RuntimeError(f"{voice_id} produced no audio")
    return wav, voice_id, speed


def get_whisper():
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel
            t0 = time.time()
            _whisper_model = WhisperModel(
                WHISPER_MODEL_NAME,
                device="cpu",
                compute_type="int8",
                local_files_only=True,
            )
            log.info("Loaded Whisper model %s in %.2fs", WHISPER_MODEL_NAME, time.time() - t0)
        return _whisper_model


def warmup_models():
    try:
        current = voice_state()["current_voice"] or ""
        if current.startswith("piper:"):
            with _piper_lock:
                _get_piper_locked(_piper_path(current))
    except Exception as e:
        log.exception("Piper warmup failed: %s", e)
    try:
        get_whisper()
    except Exception as e:
        log.exception("Whisper warmup failed: %s", e)


def wav_bytes_to_pcm16k(data: bytes) -> tuple[np.ndarray, float]:
    with wave.open(io.BytesIO(data), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if sw != 2:
        raise ValueError(f"Only 16-bit PCM WAV supported, got {sw * 8}-bit")
    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    dur = len(pcm) / float(sr) if sr > 0 else 0.0
    if sr != 16000 and len(pcm) > 0:
        target_len = int(round(len(pcm) * 16000.0 / sr))
        x_old = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
        x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm).astype(np.float32)
    return pcm, dur


def clean_for_tts(text: str) -> str:
    if not text:
        return ""
    s = re.sub(r"```[\s\S]*?```", " Код смотри в чате. ", text)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"https?://\S+", " ссылка ", s)
    s = re.sub(r"^\s{0,3}#{1,6}\s+", "", s, flags=re.MULTILINE)
    s = re.sub(r"[*_~>|]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 1500:
        s = s[:1500].rsplit(" ", 1)[0] + "."
    return s


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.info("%s - " + fmt, self.address_string(), *args)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/ensure-llm":
            try:
                self._send_json(200, ensure_llm())
            except Exception as e:
                log.exception("ensure-llm error: %s", e)
                self._send_json(500, {"ok": False, "error": str(e)})
            return
        if self.path.split("?", 1)[0] == "/unload-llm":
            try:
                self._send_json(200, unload_llm())
            except Exception as e:
                log.exception("unload-llm error: %s", e)
                self._send_json(500, {"ok": False, "error": str(e)})
            return
        path = self.path.split("?", 1)[0]
        getters = {"/voices": voice_state, "/llm-status": llm_status, "/context": context_state}
        if path in getters:
            try:
                self._send_json(200, getters[path]())
            except Exception as e:
                log.exception("%s error: %s", path, e)
                self._send_json(500, {"error": str(e)})
            return
        if path == "/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "whisper_ready": _whisper_model is not None,
                    "piper_ready": bool(_piper_voices),
                    "model": WHISPER_MODEL_NAME,
                    "voice": _load_settings().get("voice") or f"piper:{DEFAULT_PIPER_STEM}",
                },
            )
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path in ("/ensure-llm", "/unload-llm"):
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                self.rfile.read(length)
            try:
                result = ensure_llm() if path == "/ensure-llm" else unload_llm()
                self._send_json(200, result)
            except Exception as e:
                log.exception("%s error: %s", path, e)
                self._send_json(500, {"ok": False, "error": str(e)})
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > 25 * 1024 * 1024:
            self._send_json(400, {"error": "invalid content length"})
            return
        body = self.rfile.read(length)

        if self.path == "/stt":
            try:
                pcm, dur = wav_bytes_to_pcm16k(body)
                if len(pcm) < 1600:
                    self._send_json(200, {"text": "", "duration_s": dur})
                    return
                model = get_whisper()
                with _whisper_lock:
                    segments, _info = model.transcribe(
                        pcm,
                        language="ru",
                        vad_filter=True,
                        beam_size=3,
                        condition_on_previous_text=False,
                    )
                    text = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
                if _HALLUCINATION_RE.match(text) or text in {".", "..", "...", "—", "-"}:
                    text = ""
                log.info("STT %.2fs -> %r", dur, text[:120])
                self._send_json(200, {"text": text, "duration_s": round(dur, 2)})
            except Exception as e:
                log.exception("STT error: %s", e)
                self._send_json(500, {"error": str(e)})
            return

        if path in ("/voices/select", "/context"):
            try:
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON object expected")
                self._send_json(200, select_voice(payload) if path == "/voices/select" else select_context(payload))
            except ValueError as e:  # bad JSON or VoiceError
                self._send_json(400, {"error": str(e)})
            except Exception as e:
                log.exception("%s error: %s", path, e)
                self._send_json(500, {"error": str(e)})
            return

        if path == "/tts":
            try:
                payload = json.loads(body.decode("utf-8"))
                raw_text = str(payload.get("text", "") or "")
                text = clean_for_tts(raw_text)
                if not text:
                    self._send_json(400, {"error": "empty text"})
                    return
                wav_bytes, voice_id, speed = synthesize(text, payload.get("voice"), payload.get("speed"))
                log.info("TTS %s x%.2f %d chars -> %d bytes", voice_id, speed, len(text), len(wav_bytes))
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav_bytes)))
                self.end_headers()
                self.wfile.write(wav_bytes)
            except (BrokenPipeError, ConnectionError):
                # The client stopped waiting: speech was interrupted by the user.
                log.info("TTS client disconnected")
                self.close_connection = True
            except VoiceError as e:
                self._send_json(400, {"error": str(e)})
            except Exception as e:
                log.exception("TTS error: %s", e)
                self._send_json(500, {"error": str(e)})
            return

        self._send_json(404, {"error": "not found"})



LLAMA_SWAP = Path(os.environ.get("GOOSE_LLAMA_SWAP_EXE") or r"C:\AI\Router\llama-swap.exe")
LLAMA_CFG = Path(os.environ.get("GOOSE_LLAMA_SWAP_CONFIG") or os.environ.get("GOOSE_VOICE_LLAMA_CONFIG") or r"C:\AI\Router\config.yaml")
LLAMA_DIR = LLAMA_SWAP.parent
LLM_HOST = "127.0.0.1"
LLM_PORT = int(os.environ.get("GOOSE_LLM_PORT") or os.environ.get("GOOSE_VOICE_LLM_PORT") or "8085")
LLM_AUTOSTART = os.environ.get("GOOSE_LLM_AUTOSTART", "1").strip().lower() not in ("0", "false", "no", "off")
AUTOSTART_LOG = BASE_DIR / "llama_swap_autostart.log"
_llm_lock = threading.Lock()
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


def llm_listening() -> bool:
    return port_in_use(LLM_HOST, LLM_PORT)


def _pids_named(image: str) -> list[int]:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
            text=True,
            creationflags=CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return []
    pids = []
    for line in out.splitlines():
        parts = [p.strip().strip('"') for p in line.split(",")]
        if len(parts) >= 2 and parts[0].lower() == image.lower():
            try:
                pids.append(int(parts[1]))
            except ValueError:
                pass
    return pids


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (n, ctypes.c_size_t) for n in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
        )
    ]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wintypes.DWORD]


def _process_ids() -> dict[str, list[int]]:
    """Lower-case image name -> pids. In-process, so polling does not spawn tasklist."""
    out: dict[str, list[int]] = {}
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, wintypes.HANDLE(-1).value):
        return out
    try:
        entry = _PROCESSENTRY32W(dwSize=ctypes.sizeof(_PROCESSENTRY32W))
        more = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            out.setdefault(entry.szExeFile.lower(), []).append(entry.th32ProcessID)
            more = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return out


def _working_set_mb(pid: int) -> int | None:
    handle = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        mem = _PROCESS_MEMORY_COUNTERS(cb=ctypes.sizeof(_PROCESS_MEMORY_COUNTERS))
        if not _k32.K32GetProcessMemoryInfo(handle, ctypes.byref(mem), mem.cb):
            return None
        return mem.WorkingSetSize // (1024 * 1024)
    finally:
        _k32.CloseHandle(handle)


def _gpu_memory_mb() -> tuple[int | None, int | None]:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2, check=True, creationflags=CREATE_NO_WINDOW,
        ).stdout
        used, total = (int(x) for x in out.strip().splitlines()[0].split(","))
        return used, total
    except Exception:
        return None, None


def _swap_model_states() -> list[str] | None:
    """States from llama-swap /running, which only reports and never loads a model."""
    try:
        with urllib.request.urlopen(f"http://{LLM_HOST}:{LLM_PORT}/running", timeout=0.7) as resp:
            return [str(m.get("state", "")) for m in json.load(resp).get("running") or []]
    except Exception:
        return None


_STATUS_TTL = 3.0
_status_lock = threading.Lock()
_status_cache = {"at": -_STATUS_TTL, "value": None}


def llm_status() -> dict:
    with _status_lock:
        if _status_cache["value"] is not None and time.monotonic() - _status_cache["at"] < _STATUS_TTL:
            return _status_cache["value"]
        procs = _process_ids()
        servers = procs.get("llama-server.exe", []) + procs.get("basalt.exe", [])
        listening = llm_listening()
        states = _swap_model_states() if listening else None
        # /running tells "starting" from "ready"; without it a live llama-server counts as loaded.
        loaded = "ready" in states if states else bool(servers)
        ram = [mb for mb in map(_working_set_mb, servers) if mb is not None]
        used, total = _gpu_memory_mb()
        value = {
            "running": listening or bool(servers) or "llama-swap.exe" in procs,
            "model_loaded": loaded,
            "vram_used_mb": used,
            "vram_total_mb": total,
            "ram_mb": sum(ram) if ram else None,
        }
        _status_cache.update(at=time.monotonic(), value=value)
        return value


# ---- Context size ---------------------------------------------------------
# The limit lives in two places that must agree: GOOSE_CONTEXT_LIMIT in Goose (set by the UI)
# and "-c" in the llama-swap config (set here).
MIN_CONTEXT, MAX_CONTEXT = 32_000, 2_097_152
CONTEXT_PRESETS = [32_768, 65_536, 131_072, 262_144, 500_000, 1_048_576, 2_097_152]
# Above this the KV cache no longer fits next to the model in 8 GB of VRAM, so it goes to RAM.
MAX_GPU_KV_CONTEXT = 524_288
ROUTER_RELOAD_SECONDS = 4  # llama-swap --watch-config polls every 2 s
_CTX_ARG_RE = re.compile(r"(?<=\s)(?:-c|--ctx-size)\s+(\d+)")
_CTX_EXTRAS_RE = re.compile(
    r" --no-kv-offload\b| --override-kv \S+\.context_length=int:\d+ --rope-scaling yarn --rope-scale [\d.]+ --yarn-orig-ctx \d+"
)
_GGUF_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
_gguf_cache: dict[str, dict] = {}


def _read_gguf_info(path: str) -> dict:
    """Trained context and KV cache size from the GGUF header. No tensor data is read."""
    if path in _gguf_cache:
        return _gguf_cache[path]
    meta = {}
    with open(path, "rb") as f:
        def num(fmt):
            return struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))[0]

        def text():
            return f.read(num("Q")).decode("utf-8", "replace")

        def value(kind):
            if kind == 8:
                return text()
            if kind == 9:
                item, n = num("I"), num("Q")
                return [value(item) for _ in range(n)]
            return num(_GGUF_SCALARS[kind])

        if f.read(4) != b"GGUF":
            raise ValueError(f"not a GGUF file: {path}")
        num("I"), num("Q")
        for _ in range(num("Q")):
            key = text()
            if key.startswith("tokenizer."):
                break  # large arrays, and the model parameters come before them
            meta[key] = value(num("I"))
    arch = meta["general.architecture"]
    get = lambda name, default=None: meta.get(f"{arch}.{name}", default)
    info = {"arch": arch, "trained": int(get("context_length")), "kv_bytes_per_token": None}
    try:
        recurrent = get("attention.recurrent_layers")
        layers = recurrent.count(False) if isinstance(recurrent, list) else get("block_count")
        width = get("attention.key_length") + get("attention.value_length")
        # q4_0 stores 32 values in 18 bytes.
        info["kv_bytes_per_token"] = round(layers * get("attention.head_count_kv") * width * 18 / 32)
    except (TypeError, AttributeError):
        pass
    _gguf_cache[path] = info
    return info


def _llama_cmd_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines(keepends=True) if ln.lstrip().startswith("cmd:") and "llama-server" in ln]


# Basalt (.basalt models) sets the context with --max-context instead of -c / --ctx-size.
_BASALT_CTX_RE = re.compile(r"(?<=\s)--max-context(?:\s+|=)(\d+)")


def _engine_cmd_lines(text: str) -> list[tuple[str, str]]:
    """(engine, line) for every model command: "llama" (llama-server) or "basalt" (basalt.exe)."""
    out = []
    for ln in text.splitlines(keepends=True):
        if not ln.lstrip().startswith("cmd:"):
            continue
        low = ln.lower()
        if "llama-server" in low:
            out.append(("llama", ln))
        elif "basalt" in low:
            out.append(("basalt", ln))
    return out


def _basalt_cmd_with_context(line: str, limit: int) -> str:
    found = list(_BASALT_CTX_RE.finditer(line))
    if len(found) > 1:
        raise RuntimeError("several --max-context arguments in the basalt command")
    if found:
        m = found[0]
        sep = "=" if "=" in m.group(0) else " "
        return line[:m.start()] + f"--max-context{sep}{limit}" + line[m.end():]
    # No --max-context yet: append it, inside the YAML quotes if the command is quoted.
    body = line.rstrip("\r\n")
    eol = line[len(body):]
    tail = body.rstrip()
    spaces = body[len(tail):]
    if len(tail) >= 2 and tail[-1] in "'\"" and tail[-1] == tail.lstrip().split(":", 1)[-1].strip()[:1]:
        tail = tail[:-1].rstrip() + f" --max-context {limit}" + tail[-1]
    else:
        tail = tail + f" --max-context {limit}"
    return tail + spaces + eol


def _cmd_with_context(line: str, limit: int) -> str:
    line = _CTX_EXTRAS_RE.sub("", line)
    if len(_CTX_ARG_RE.findall(line)) != 1:
        raise RuntimeError("no single -c argument in the llama-server command")
    args = f"-c {limit}"
    if limit > MAX_GPU_KV_CONTEXT:
        args += " --no-kv-offload"
    model = re.search(r'-m\s+"([^"]+)"', line)
    info = _read_gguf_info(model.group(1)) if model else None
    if info and limit > info["trained"]:
        # llama-server caps a slot at the trained context, so raise that value and stretch RoPE.
        args += (
            f" --override-kv {info['arch']}.context_length=int:{limit} --rope-scaling yarn"
            f" --rope-scale {limit / info['trained']:.4g} --yarn-orig-ctx {info['trained']}"
        )
    return _CTX_ARG_RE.sub(lambda _: args, line)


def _apply_router_context(limit: int) -> bool:
    """Write the limit into the llama-swap config. Returns True if the file changed."""
    raw = LLAMA_CFG.read_bytes()
    text = raw.decode("utf-8-sig")
    entries = _engine_cmd_lines(text)
    if not entries:
        raise RuntimeError(f"no llama-server or basalt models in {LLAMA_CFG}")
    new = text
    for engine, line in entries:
        updated = _cmd_with_context(line, limit) if engine == "llama" else _basalt_cmd_with_context(line, limit)
        new = new.replace(line, updated, 1)
    if new == text:
        return False
    backup = LLAMA_CFG.with_name(LLAMA_CFG.name + ".bak-before-goose-context")
    if not backup.exists():
        shutil.copy2(LLAMA_CFG, backup)
    tmp = LLAMA_CFG.with_name(LLAMA_CFG.name + ".tmp")
    tmp.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + new.encode("utf-8"))
    os.replace(tmp, LLAMA_CFG)
    log.info("Router context set to %d", limit)
    return True


def _sync_router_context(limit: int) -> bool:
    """Apply the limit and, if the router is running, wait until it uses the new config."""
    if not _apply_router_context(limit):
        return False
    if llm_listening():
        time.sleep(ROUTER_RELOAD_SECONDS)
        try:
            urllib.request.urlopen(f"http://{LLM_HOST}:{LLM_PORT}/unload", timeout=20).close()
        except Exception as e:
            log.warning("Unload after context change failed: %s", e)
    with _status_lock:
        _status_cache["value"] = None
    return True


def _custom_provider_path() -> Path | None:
    override = os.environ.get("GOOSE_CUSTOM_LLAMA_SWAP_JSON")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Block" / "goose" / "config" / "custom_providers" / "custom_llama_swap.json"
    return None


def _update_provider_context(limit: int) -> bool:
    """Keep context_limit in Goose's custom_llama_swap provider in step with the router."""
    path = _custom_provider_path()
    if path is None or not path.exists():
        return False
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")
        data = json.loads(text)
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return False
        changed = False
        for model in models:
            if isinstance(model, dict) and model.get("context_limit") != limit:
                model["context_limit"] = limit
                changed = True
        if not changed:
            return False
        indent = 2
        m = re.search(r"\n([ \t]+)\S", text)
        if m:
            indent = m.group(1)
        nl = "\r\n" if "\r\n" in text else "\n"
        out = json.dumps(data, ensure_ascii=False, indent=indent).replace("\n", nl)
        if text.endswith(("\n", "\r\n")):
            out += nl
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + out.encode("utf-8"))
        os.replace(tmp, path)
        log.info("Provider context_limit set to %d", limit)
        return True
    except Exception as e:
        log.warning("Cannot update %s: %s", path, e)
        return False


def _saved_context() -> int | None:
    with _settings_lock:
        value = _load_settings().get("context_limit")
    return value if type(value) is int and MIN_CONTEXT <= value <= MAX_CONTEXT else None


def context_state() -> dict:
    state = {
        "limit": _saved_context(), "router_limit": None, "trained": None, "kv_bytes_per_token": None,
        "min": MIN_CONTEXT, "max": MAX_CONTEXT, "presets": CONTEXT_PRESETS,
    }
    try:
        engine, line = _engine_cmd_lines(LLAMA_CFG.read_text(encoding="utf-8-sig"))[0]
        if engine == "llama":
            found = _CTX_ARG_RE.search(line)
            state["router_limit"] = int(found.group(1)) if found else None
            model = re.search(r'-m\s+"([^"]+)"', line)
            if model:
                info = _read_gguf_info(model.group(1))
                state.update(trained=info["trained"], kv_bytes_per_token=info["kv_bytes_per_token"])
        else:
            # .basalt has no GGUF header here: trained / KV size stay unknown (null).
            found = _BASALT_CTX_RE.search(line)
            state["router_limit"] = int(found.group(1)) if found else None
    except Exception as e:
        log.warning("Cannot read model context info: %s", e)
    if state["limit"] is None:
        # Nothing picked in Goose yet: the limit in the router config is the current one.
        state["limit"] = state["router_limit"]
    return state


def select_context(payload) -> dict:
    limit = payload.get("limit") if isinstance(payload, dict) else None
    if type(limit) is not int or not MIN_CONTEXT <= limit <= MAX_CONTEXT:
        raise ValueError(f"limit must be an integer between {MIN_CONTEXT} and {MAX_CONTEXT}")
    with _llm_lock:
        changed = _sync_router_context(limit)
        _update_provider_context(limit)
        with _settings_lock:
            saved = _load_settings()
            saved["context_limit"] = limit
            _save_settings(saved)
    return {**context_state(), "changed": changed}


def ensure_llm() -> dict:
    # Start-AI / Refresh-Models regenerate the router config, so re-apply the chosen context.
    limit = _saved_context()
    if limit is not None:
        try:
            with _llm_lock:
                _sync_router_context(limit)
                _update_provider_context(limit)
        except Exception as e:
            log.warning("Cannot apply context %d: %s", limit, e)
    if llm_listening():
        return {"ok": True, "started": False, "listening": True}
    if not LLM_AUTOSTART:
        return {"ok": True, "started": False, "listening": False, "note": "autostart disabled"}
    with _llm_lock:
        if llm_listening():
            return {"ok": True, "started": False, "listening": True}
        if not LLAMA_SWAP.exists() or not LLAMA_CFG.exists():
            return {"ok": False, "started": False, "listening": False, "error": "llama-swap.exe or config.yaml not found"}
        log_f = open(AUTOSTART_LOG, "ab")
        try:
            subprocess.Popen(
                [
                    str(LLAMA_SWAP),
                    "--config",
                    str(LLAMA_CFG),
                    "--listen",
                    f"{LLM_HOST}:{LLM_PORT}",
                    "--watch-config",
                ],
                cwd=str(LLAMA_DIR),
                stdout=log_f,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
        except Exception as e:
            log.exception("Failed to start llama-swap: %s", e)
            return {"ok": False, "started": False, "listening": False, "error": str(e)}
        log.info("Started llama-swap.exe for 127.0.0.1:8085")
        deadline = time.time() + 12
        while time.time() < deadline:
            if llm_listening():
                return {"ok": True, "started": True, "listening": True}
            time.sleep(0.2)
        return {"ok": False, "started": True, "listening": False, "error": "llama-swap did not start listening on 8085"}


def unload_llm() -> dict:
    freed = []
    notes = []
    if llm_listening():
        try:
            req = urllib.request.Request(f"http://{LLM_HOST}:{LLM_PORT}/unload", method="GET")
            with urllib.request.urlopen(req, timeout=20) as resp:
                notes.append(f"llama-swap /unload HTTP {resp.status}")
        except Exception as e:
            notes.append(f"llama-swap /unload failed: {e}")
        time.sleep(0.4)
    for pid in _pids_named("llama-server.exe"):
        try:
            subprocess.check_call(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            freed.append({"name": "llama-server.exe", "pid": pid})
        except Exception as e:
            notes.append(f"taskkill llama-server {pid} failed: {e}")
    still = _pids_named("llama-server.exe")
    with _status_lock:
        _status_cache["value"] = None
    log.info("unload-llm notes=%s freed=%s still=%s", notes, freed, still)
    return {
        "ok": len(still) == 0,
        "unloaded": len(still) == 0,
        "freed_processes": freed,
        "llama_swap_listening": llm_listening(),
        "notes": notes,
    }


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def main():
    if port_in_use(HOST, PORT):
        log.info("Port %d already in use; exiting cleanly.", PORT)
        return
    threading.Thread(target=warmup_models, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), BridgeHandler)
    log.info("Local Live Voice bridge listening on http://%s:%d", HOST, PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
