import io
import json
import logging
import os
import re
import socket
import subprocess
import urllib.request
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
VOICE_MODEL = BASE_DIR / "voices" / "ru_RU-dmitri-medium.onnx"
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
_piper_voice = None
_whisper_model = None

_HALLUCINATION_RE = re.compile(
    r"^(?:субтитры\s+сделал|редактор\s+субтитров|продолжение\s+следует|спасибо\s+за\s+просмотр|подписывайтесь\s+на\s+канал|thank\s+you\s+for\s+watching|thanks\s+for\s+watching)[\s\S]*$",
    re.IGNORECASE,
)


def get_piper():
    global _piper_voice
    with _piper_lock:
        if _piper_voice is None:
            from piper_tts.voice import PiperVoice
            if not VOICE_MODEL.exists():
                raise FileNotFoundError(f"Piper voice model not found: {VOICE_MODEL}")
            t0 = time.time()
            _piper_voice = PiperVoice.load(str(VOICE_MODEL))
            log.info("Loaded Piper voice %s in %.2fs", VOICE_MODEL.name, time.time() - t0)
        return _piper_voice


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
        get_piper()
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
        if self.path == "/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "whisper_ready": _whisper_model is not None,
                    "piper_ready": _piper_voice is not None,
                    "model": WHISPER_MODEL_NAME,
                    "voice": VOICE_MODEL.name,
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

        if self.path == "/tts":
            try:
                payload = json.loads(body.decode("utf-8"))
                raw_text = str(payload.get("text", "") or "")
                text = clean_for_tts(raw_text)
                if not text:
                    self._send_json(400, {"error": "empty text"})
                    return
                voice = get_piper()
                buf = io.BytesIO()
                with _piper_lock:
                    with wave.open(buf, "wb") as wf:
                        voice.synthesize_wav(text, wf)
                wav_bytes = buf.getvalue()
                log.info("TTS %d chars -> %d bytes", len(text), len(wav_bytes))
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav_bytes)))
                self.end_headers()
                self.wfile.write(wav_bytes)
            except Exception as e:
                log.exception("TTS error: %s", e)
                self._send_json(500, {"error": str(e)})
            return

        self._send_json(404, {"error": "not found"})



# Paths of llama-swap. Override with environment variables if your install differs.
LLAMA_SWAP = Path(os.environ.get("GOOSE_LLAMA_SWAP_EXE", r"C:\AI\Router\llama-swap.exe"))
LLAMA_CFG = Path(os.environ.get("GOOSE_LLAMA_SWAP_CONFIG", r"C:\AI\Router\config.yaml"))
LLAMA_DIR = LLAMA_SWAP.parent
LLM_HOST = "127.0.0.1"
LLM_PORT = int(os.environ.get("GOOSE_LLM_PORT", "8085"))
# Set GOOSE_LLM_AUTOSTART=0 if you run another local server (Ollama, LM Studio) yourself.
LLM_AUTOSTART = os.environ.get("GOOSE_LLM_AUTOSTART", "1") != "0"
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


def ensure_llm() -> dict:
    if not LLM_AUTOSTART:
        return {"ok": llm_listening(), "started": False, "listening": llm_listening(), "autostart": False}
    if llm_listening():
        return {"ok": True, "started": False, "listening": True}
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
                    f"127.0.0.1:{LLM_PORT}",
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
        log.info(f"Started llama-swap.exe for 127.0.0.1:{LLM_PORT}")
        deadline = time.time() + 12
        while time.time() < deadline:
            if llm_listening():
                return {"ok": True, "started": True, "listening": True}
            time.sleep(0.2)
        return {"ok": False, "started": True, "listening": False, "error": f"llama-swap did not start listening on {LLM_PORT}"}


def unload_llm() -> dict:
    freed = []
    notes = []
    if llm_listening():
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{LLM_PORT}/unload", method="GET")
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
