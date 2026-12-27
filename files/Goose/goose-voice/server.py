import io
import os
import re
import subprocess
import sys
import wave
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import numpy as np
import sounddevice as sd
from mcp.server.mcpserver import MCPServer

BASE_DIR = Path(__file__).resolve().parent
VOICE_MODEL = BASE_DIR / "voices" / "ru_RU-dmitri-medium.onnx"
ADB_EXE = Path(os.environ.get("GOOSE_ADB_EXE", r"C:\AI\platform-tools\adb.exe"))
WHISPER_MODEL_NAME = os.environ.get("GOOSE_VOICE_WHISPER_MODEL", "small")

mcp = MCPServer("goose-voice")

_piper_voice = None
_whisper_model = None


def _get_piper():
    global _piper_voice
    if _piper_voice is None:
        from piper_tts.voice import PiperVoice
        if not VOICE_MODEL.exists():
            raise FileNotFoundError(f"Piper voice model not found: {VOICE_MODEL}")
        _piper_voice = PiperVoice.load(str(VOICE_MODEL))
    return _piper_voice


def _get_whisper():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel(WHISPER_MODEL_NAME, device="cpu", compute_type="int8")
    return _whisper_model


def _find_device(query: str | None, *, kind: str) -> tuple[int | None, str]:
    """Find a sounddevice index by case-insensitive substring match."""
    devices = sd.query_devices()
    ch_key = "max_output_channels" if kind == "output" else "max_input_channels"

    if not query:
        default_idx = sd.default.device[1 if kind == "output" else 0]
        if default_idx is not None and default_idx >= 0:
            return int(default_idx), devices[int(default_idx)]["name"]
        return None, "system default"

    q = query.lower().strip()
    matches = []
    for idx, dev in enumerate(devices):
        if dev[ch_key] > 0 and q in dev["name"].lower():
            matches.append((idx, dev))

    if not matches:
        available = [d["name"] for d in devices if d[ch_key] > 0]
        raise ValueError(
            f"No {kind} device matching {query!r}. Available: {', '.join(available[:12])}"
        )

    # Prefer WASAPI hostapi if available, then DirectSound/MME
    hostapis = sd.query_hostapis()
    def _rank(item):
        _, dev = item
        api_name = hostapis[dev["hostapi"]]["name"].lower()
        if "wasapi" in api_name:
            return 0
        if "directsound" in api_name:
            return 1
        if "mme" in api_name:
            return 2
        return 3

    matches.sort(key=_rank)
    best_idx, best_dev = matches[0]
    return best_idx, best_dev["name"]


def synthesize_to_pcm(text: str) -> tuple[np.ndarray, int]:
    """Synthesize text with Piper and return (float32 mono numpy array, sample_rate)."""
    voice = _get_piper()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        voice.synthesize_wav(text, wf)
    buf.seek(0)
    with wave.open(buf, "rb") as wf:
        sr = wf.getframerate()
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if sampwidth != 2:
        raise ValueError(f"Unexpected Piper sample width: {sampwidth}")
    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if n_channels > 1:
        pcm = pcm.reshape(-1, n_channels)
    return pcm, sr


@mcp.tool()
def speak(text: str, output_device: str | None = None) -> str:
    """Synthesize Russian speech locally with Piper TTS and play it on speakers or a virtual audio cable (e.g. 'CABLE Input')."""
    text = (text or "").strip()
    if not text:
        return "Error: text is empty."
    dev_idx, dev_name = _find_device(output_device, kind="output")
    pcm, sr = synthesize_to_pcm(text)
    if pcm.size == 0:
        return "Error: Piper produced empty audio."
    sd.play(pcm, sr, device=dev_idx)
    sd.wait()
    dur = len(pcm) / float(sr)
    return f"Spoke {dur:.2f}s on output device [{dev_idx}] {dev_name}."


@mcp.tool()
def listen(
    duration_sec: float = 6.0,
    input_device: str | None = None,
    language: str = "ru",
) -> str:
    """Record audio from microphone (or virtual cable like 'CABLE Output') and transcribe locally using faster-whisper on CPU."""
    dur = max(1.0, min(float(duration_sec), 60.0))
    dev_idx, dev_name = _find_device(input_device, kind="input")
    sr = 16000
    frames = int(dur * sr)
    recording = sd.rec(frames, samplerate=sr, channels=1, dtype="float32", device=dev_idx)
    sd.wait()
    audio = recording.reshape(-1)
    rms = float(np.sqrt(np.mean(audio ** 2))) if audio.size else 0.0
    if rms < 1e-4:
        return f"[No speech detected: near-silent audio (rms={rms:.6f}) on [{dev_idx}] {dev_name}]"

    model = _get_whisper()
    lang = language.strip() if language and language.strip().lower() != "auto" else None
    segments, info = model.transcribe(audio, language=lang, vad_filter=True)
    text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
    if not text:
        return f"[No speech recognized on [{dev_idx}] {dev_name} (rms={rms:.4f})]"
    return text


@mcp.tool()
def phone_call(number: str) -> str:
    """Place a phone call on the connected Samsung Galaxy S25 Ultra via ADB (requires USB or ADB Wi-Fi connection)."""
    raw = (number or "").strip()
    sanitized = re.sub(r"[^0-9+]", "", raw)
    if not sanitized or not re.search(r"\d{3,}", sanitized):
        return f"Error: invalid phone number {raw!r}."
    if not ADB_EXE.exists():
        return f"Error: adb.exe not found at {ADB_EXE}."

    check = subprocess.run(
        [str(ADB_EXE), "devices"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    lines = [ln.strip() for ln in check.stdout.splitlines()[1:] if ln.strip()]
    authorized = [ln.split()[0] for ln in lines if "\tdevice" in ln or ln.endswith(" device")]
    if not authorized:
        detail = "; ".join(lines) if lines else "no devices attached"
        return (
            f"Samsung S25 Ultra is not connected via ADB ({detail}). "
            "Connect the phone over USB (with USB debugging enabled) or ADB Wi-Fi and try again."
        )

    res = subprocess.run(
        [
            str(ADB_EXE),
            "-s",
            authorized[0],
            "shell",
            "am",
            "start",
            "-a",
            "android.intent.action.CALL",
            "-d",
            f"tel:{sanitized}",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if res.returncode != 0:
        return f"ADB call failed (exit {res.returncode}): {(res.stderr or res.stdout).strip()}"
    return f"Dialing {sanitized} on device {authorized[0]}: {res.stdout.strip()}"


@mcp.tool()
def list_audio_devices() -> str:
    """List available Windows audio input and output devices (including microphones, speakers, and VB-Audio Virtual Cable)."""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    def_in, def_out = sd.default.device
    lines = ["=== OUTPUT DEVICES ==="]
    for idx, d in enumerate(devices):
        if d["max_output_channels"] > 0:
            api = hostapis[d["hostapi"]]["name"]
            mark = " [DEFAULT]" if idx == def_out else ""
            lines.append(f"  [{idx}] {d['name']} ({api}, ch={d['max_output_channels']}){mark}")
    lines.append("=== INPUT DEVICES ===")
    for idx, d in enumerate(devices):
        if d["max_input_channels"] > 0:
            api = hostapis[d["hostapi"]]["name"]
            mark = " [DEFAULT]" if idx == def_in else ""
            lines.append(f"  [{idx}] {d['name']} ({api}, ch={d['max_input_channels']}){mark}")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run(transport="stdio")
