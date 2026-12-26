"""
Windows WASAPI Loopback + Microphone "ears" (faster-whisper) and autonomous
trigger-word + global hotkey voice bot responder for soundpad-tool.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import math
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from urllib.parse import urlparse
import numpy as np
from pa_lock import PA_LOCK
from scipy.signal import resample_poly

DEFAULT_CONFIG: dict[str, Any] = {
    "trigger_words": ["бот", "эй бот", "нейросеть", "саундпад"],
    "hotkey": "ctrl+alt+f9",
    "llm_url": "http://127.0.0.1:8085/v1",
    "llm_api_key": "",
    "llm_model": "Qwen4-35B-A3B-Uncensored-NVFP4",
    "context_seconds": 300,
    "context_limit": 25,
    "max_tokens": 180,
    "think_max_tokens": 400,
    "think_mode": True,
    "custom_context": "",
    "temperature": 0.55,
    "top_p": 0.9,
    "presence_penalty": 0.1,
    "voice": "eugene",
    "speakers": True,
    "mic": True,
    "whisper_model": "small",
    "whisper_device": "cpu",
    "whisper_compute_type": "int8",
    "rms_threshold": 0.008,
    "silence_seconds": 0.75,
    "min_utterance_seconds": 0.45,
    "max_utterance_seconds": 8.0,
    "reply_mode": "always",
    "barge_in": True,
    "barge_in_rms_multiplier": 1.8,
    "barge_in_min_seconds": 0.25,
    "barge_in_residual_threshold": 0.02,
    "output_mode": "vbcable",
    "whisper_beam_size": 2,
    "whisper_initial_prompt": "Ну, короче, слушай, я думаю, что мы сейчас пойдём на точку Б. Да ладно тебе, это же просто игра, чувак. А ты чё, серьёзно?",
    "reply_cooldown_seconds": 2.0,
    "system_prompt": "Ты умный, точный голосовой собеседник и ассистент. Отвечай строго по делу, конкретно и на чистом русском языке — без случайных английских слов и без шаблонных фраз вроде «Конечно!», «Отличный вопрос!» или «Как ИИ». Не шути и не ёрничай без повода: подстраивайся под тон разговора. Если спрашивают факт, настройку или совет — давай точный, практичный и продуманный ответ. Держи в голове всю нить разговора за последние минуты и не повторяй уже сказанное. Говори естественно, как в живой речи: 2-4 ёмких предложения, без списков, звёздочек и разметки. Если в контексте есть роль или [Подсказка боту] — органично учти их, но никогда не произноси вслух, что тебе что-то подсказали.",
}

# Common Whisper hallucinations on silence/noise in Russian
_HALLUCINATION_SUBSTRINGS = (
    "субтитры сделал",
    "субтитры субтитров",
    "субтитры подготовил",
    "субтитры создавал",
    "субтитры добавил",
    "редактор субтитров",
    "продолжение следует",
    "подписывайтесь на канал",
    "спасибо за просмотр",
    "ставьте лайки",
    "до новых встреч",
    "amara.org",
    "dimatorzok",
    "субтитры предоставлены",
)

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012


def _parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse hotkey string like 'ctrl+alt+f9' into (win32_mods, vk_code)."""
    parts = [p.strip().lower() for p in (spec or "").split("+") if p.strip()]
    mods = _MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= _MOD_CONTROL
        elif p == "alt":
            mods |= _MOD_ALT
        elif p == "shift":
            mods |= _MOD_SHIFT
        elif p in ("win", "meta", "super"):
            mods |= _MOD_WIN
        elif re.fullmatch(r"f([1-9]|1[0-2])", p):
            vk = 0x70 + (int(p[1:]) - 1)  # VK_F1..VK_F12
        elif len(p) == 1 and "a" <= p <= "z":
            vk = ord(p.upper())
        elif len(p) == 1 and "0" <= p <= "9":
            vk = ord(p)
        elif p == "space":
            vk = 0x20
        elif p == "insert":
            vk = 0x2D
        elif p == "home":
            vk = 0x24
        elif p == "end":
            vk = 0x23
        elif p in ("pause", "break"):
            vk = 0x13
    if vk == 0:
        raise ValueError(f"Unsupported hotkey specification: {spec!r}")
    return mods, vk


def _is_hallucination(text: str) -> bool:
    clean = text.strip()
    if not clean:
        return True
    alnum = re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9]", "", clean)
    if len(alnum) < 2:
        return True
    low = clean.lower()
    if low.startswith("субтитры"):
        return True
    for bad in _HALLUCINATION_SUBSTRINGS:
        if bad in low:
            return True
    words = re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]+", low)
    if len(words) >= 4 and len(set(words)) == 1:
        return True
    return False


def _clean_for_tts(text: str) -> str:
    """Strip <think> blocks, markdown symbols, bullets, and extra whitespace."""
    if not text:
        return ""
    text = re.sub(r"<think>.*?</think>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"</?think>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\x60\x60\x60.*?\x60\x60\x60", " ", text, flags=re.DOTALL)
    text = re.sub(r"[*#\x60_~>]+", " ", text)
    text = re.sub(r"^\s*[-•—]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _matches_trigger(text: str, triggers: list[str]) -> Optional[str]:
    low = (text or "").lower()
    for trig in triggers:
        t = (trig or "").strip().lower()
        if not t:
            continue
        if len(t) <= 4 and " " not in t:
            if re.search(rf"(?<![а-яёa-z0-9]){re.escape(t)}", low):
                return trig
        else:
            if t in low:
                return trig
    return None


def _resample_to_16k(pcm_int16: bytes, channels: int, native_rate: int) -> np.ndarray:
    samples = np.frombuffer(pcm_int16, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        n = (len(samples) // channels) * channels
        samples = samples[:n].reshape(-1, channels).mean(axis=1)
    if native_rate == 16000 or len(samples) == 0:
        return samples
    g = math.gcd(16000, int(native_rate))
    up = 16000 // g
    down = int(native_rate) // g
    return resample_poly(samples, up, down).astype(np.float32, copy=False)


_FILLER_WORDS = {
    "ну", "эм", "эмм", "мм", "ммм", "ага", "угу", "типа", "короче", "да", "окей", "ок",
    "ладно", "блин", "бля", "эээ", "ээ", "ааа", "аа", "так", "вот", "значит", "слушай",
    "алло", "хм", "хмм", "ого", "ой", "ах", "ух", "не", "нет", "чё", "че", "а",
}


def _is_filler_only(text: str) -> bool:
    """True if the utterance is just 1-2 filler words (no question, no substance)."""
    if "?" in (text or ""):
        return False
    words = re.findall(r"[a-zA-Zа-яА-ЯёЁ]+", (text or "").lower())
    if not words or len(words) > 2:
        return False
    return all(w in _FILLER_WORDS for w in words)


_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal")


def _is_local_llm_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return True
    return host in _LOCAL_HOSTS or host.startswith("192.168.") or host.startswith("10.")


def mask_api_key(key: str) -> str:
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    prefix = key[:3] if "-" in key[:6] else key[:2]
    return f"{prefix}...{key[-4:]}"


def _as_bool(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(v)


class _StreamListener:
    """Callback-based PyAudio stream with RMS VAD and silence-timeout flush."""

    def __init__(
        self,
        pa: Any,
        device_info: dict[str, Any],
        source_name: str,
        out_queue: queue.Queue,
        is_muted_fn: Callable[[], bool],
        rms_threshold: float,
        silence_seconds: float,
        min_seconds: float,
        max_seconds: float,
        ref_sink: Optional[Callable[[np.ndarray], None]] = None,
        barge: Optional["EarsManager"] = None,
        raw_sink: Optional[Callable[[bytes, int, int], None]] = None,
    ) -> None:
        self.ref_sink = ref_sink
        self.raw_sink = raw_sink
        self.barge = barge
        self._preroll: list[np.ndarray] = []
        self._barge_pending: list[tuple[float, np.ndarray]] = []
        self._barge_voiced = 0.0
        self._barged = False
        self.pa = pa
        self.device_info = device_info
        self.source_name = source_name
        self.out_queue = out_queue
        self.is_muted_fn = is_muted_fn
        self.rms_threshold = rms_threshold
        self.silence_seconds = silence_seconds
        self.min_seconds = min_seconds
        self.max_seconds = max_seconds

        self.channels = max(1, int(device_info.get("maxInputChannels", 1)))
        self.native_rate = int(round(float(device_info.get("defaultSampleRate", 48000))))
        self.frames_per_buffer = max(256, int(self.native_rate * 0.1))

        self._buf_lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._speech_samples = 0
        self._last_voice_ts = 0.0
        self._in_speech = False
        self._stream = None
        self._stopped = False

    def start(self) -> None:
        import pyaudiowpatch as pyaudio

        with PA_LOCK:
            self._stream = self.pa.open(
                format=pyaudio.paInt16,
                channels=self.channels,
                rate=self.native_rate,
                input=True,
                input_device_index=int(self.device_info["index"]),
                frames_per_buffer=self.frames_per_buffer,
                stream_callback=self._callback,
            )
        self._stream.start_stream()

    def _callback(self, in_data: bytes, frame_count: int, time_info: Any, status: int):
        import pyaudiowpatch as pyaudio

        if self._stopped:
            return (None, pyaudio.paComplete)
        now = time.monotonic()
        if self.raw_sink is not None and in_data:
            # Pass native mic frames to the VB-Cable mixer (always, even while muted/speaking).
            try:
                self.raw_sink(in_data, self.channels, self.native_rate)
            except Exception:
                pass
        try:
            audio_16k = _resample_to_16k(in_data, self.channels, self.native_rate)
        except Exception:
            return (None, pyaudio.paContinue)
        if len(audio_16k) == 0:
            return (None, pyaudio.paContinue)
        if self.ref_sink is not None:
            # Loopback: always keep a reference copy (for echo-aware barge-in), even while muted.
            try:
                self.ref_sink(audio_16k)
            except Exception:
                pass
        if self.is_muted_fn():
            with self._buf_lock:
                self._reset_locked()
                self._preroll.clear()
                self._barge_voiced = 0.0
                self._barged = False
            return (None, pyaudio.paContinue)

        try:
            if self.barge is not None and self.barge._barge_active_for_mic():
                self._mic_barge_frame(audio_16k, now)
                return (None, pyaudio.paContinue)
            if self._barged and not self._in_speech:
                self._barged = False
            rms = float(np.sqrt(np.mean(audio_16k * audio_16k)))
            to_flush: Optional[np.ndarray] = None
            with self._buf_lock:
                if rms >= self.rms_threshold:
                    if not self._in_speech:
                        self._in_speech = True
                    self._last_voice_ts = now
                    self._chunks.append(audio_16k)
                    self._speech_samples += len(audio_16k)
                    if (self._speech_samples / 16000.0) >= self.max_seconds:
                        to_flush = self._pop_utterance_locked()
                elif self._in_speech:
                    self._chunks.append(audio_16k)
                    self._speech_samples += len(audio_16k)
                    if (now - self._last_voice_ts) >= self.silence_seconds or (
                        self._speech_samples / 16000.0
                    ) >= self.max_seconds:
                        to_flush = self._pop_utterance_locked()
            if to_flush is not None:
                self._enqueue(to_flush)
        except Exception:
            pass
        return (None, pyaudio.paContinue)

    def _mic_barge_frame(self, audio_16k: np.ndarray, now: float) -> None:
        """Mic frames while the bot is speaking: watch for the user interrupting."""
        mgr = self.barge
        frame_sec = len(audio_16k) / 16000.0
        to_flush: Optional[np.ndarray] = None
        trigger = False
        with self._buf_lock:
            if not self._barged:
                # Keep ~0.4 s pre-roll so the first word of the interruption is not lost.
                self._preroll.append(audio_16k)
                # Analyse frames ~90 ms late so the loopback reference (which lags the mic by ~19 ms)
                # already contains the matching playback.
                self._barge_pending.append((now, audio_16k))
                ready = [x for x in self._barge_pending if now - x[0] >= 0.09]
                self._barge_pending = [x for x in self._barge_pending if now - x[0] < 0.09]
                total = sum(len(c) for c in self._preroll)
                while self._preroll and total - len(self._preroll[0]) >= int(0.4 * 16000):
                    total -= len(self._preroll.pop(0))
                if mgr._in_barge_grace():
                    self._barge_voiced = 0.0
                    return
                thr = mgr._barge_threshold()
                for t_f, fr in ready:
                    residual = mgr._echo_residual_rms(fr, t_f)
                    fsec = len(fr) / 16000.0
                    if residual >= thr:
                        self._barge_voiced += fsec
                    else:
                        self._barge_voiced = max(0.0, self._barge_voiced - fsec * 0.5)
                if ready and self._barge_voiced >= mgr._barge_min_seconds():
                    self._barged = True
                    self._in_speech = True
                    self._chunks = list(self._preroll)
                    self._speech_samples = sum(len(c) for c in self._chunks)
                    self._last_voice_ts = now
                    self._preroll = []
                    self._barge_voiced = 0.0
                    trigger = True
            else:
                rms = float(np.sqrt(np.mean(audio_16k * audio_16k)))
                self._chunks.append(audio_16k)
                self._speech_samples += len(audio_16k)
                if rms >= self.rms_threshold:
                    self._last_voice_ts = now
                elif (now - self._last_voice_ts) >= self.silence_seconds:
                    to_flush = self._pop_utterance_locked()
                    self._barged = False
                if (self._speech_samples / 16000.0) >= self.max_seconds:
                    to_flush = self._pop_utterance_locked()
                    self._barged = False
        if trigger:
            mgr._on_barge_in("voice")
        if to_flush is not None:
            self._enqueue(to_flush)

    def check_silence_timeout(self) -> None:
        """Flush buffered speech if WASAPI loopback stops sending callbacks on silence."""
        now = time.monotonic()
        to_flush: Optional[np.ndarray] = None
        with self._buf_lock:
            if self.is_muted_fn():
                self._reset_locked()
                return
            if self._in_speech and (now - self._last_voice_ts) >= self.silence_seconds:
                to_flush = self._pop_utterance_locked()
        if to_flush is not None:
            self._enqueue(to_flush)

    def _reset_locked(self) -> None:
        self._chunks.clear()
        self._speech_samples = 0
        self._in_speech = False

    def _pop_utterance_locked(self) -> Optional[np.ndarray]:
        if not self._chunks:
            self._reset_locked()
            return None
        dur = self._speech_samples / 16000.0
        if dur < self.min_seconds:
            self._reset_locked()
            return None
        audio = np.concatenate(self._chunks)
        self._reset_locked()
        return audio

    def _enqueue(self, audio: np.ndarray) -> None:
        try:
            self.out_queue.put_nowait((self.source_name, audio))
        except queue.Full:
            try:
                self.out_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.out_queue.put_nowait((self.source_name, audio))
            except queue.Full:
                pass

    def stop(self) -> None:
        self._stopped = True
        if self._stream is not None:
            try:
                with PA_LOCK:
                    self._stream.stop_stream()
            except Exception:
                pass
            try:
                with PA_LOCK:
                    self._stream.close()
            except Exception:
                pass
            self._stream = None


class EarsManager:
    """Manages WASAPI audio capture, faster-whisper STT, rolling context, triggers, and hotkey."""

    def __init__(
        self,
        base_dir: Path,
        speak_callback: Callable[..., dict[str, Any]],
    ) -> None:
        self.base_dir = Path(base_dir)
        self.config_path = self.base_dir / "ears_config.json"
        self.speak_callback = speak_callback
        self.stop_callback: Optional[Callable[[], Any]] = None
        # Streaming pipeline hooks (set by server.py).
        self.stream_speak_callback: Optional[Callable[..., dict[str, Any]]] = None
        self.mic_tap: Optional[Callable[[bytes, int, int], None]] = None
        self.output_mode_changed: Optional[Callable[[str], Any]] = None
        self.before_capture_start: Optional[Callable[[], Any]] = None
        self.after_capture_start: Optional[Callable[[], Any]] = None

        self._state_lock = threading.RLock()
        self._buffer_lock = threading.Lock()
        self._reply_lock = threading.Lock()
        self._whisper_lock = threading.Lock()

        self._buffer: deque[dict[str, Any]] = deque(maxlen=150)
        self._whisper: Any = None
        self._whisper_key: Optional[tuple[str, str, str]] = None

        self._running = False
        self._source = "both"
        self._auto_reply = False
        self._active_reply_mode = "always"
        self._last_auto_text = ""
        self._last_auto_text_ts = 0.0
        self._last_bot_text = ""
        self._active_triggers: list[str] = []
        self._active_voice: str = "eugene"
        self._active_devices: dict[str, Any] = {}
        self._device_errors: list[str] = []

        self._pa: Any = None
        self._listeners: list[_StreamListener] = []
        self._audio_queue: queue.Queue = queue.Queue(maxsize=32)
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._flush_thread: Optional[threading.Thread] = None

        self._hotkey_thread: Optional[threading.Thread] = None
        self._hotkey_thread_id: Optional[int] = None
        self._hotkey_registered = False
        self._hotkey_spec = ""
        self._hotkey_error: Optional[str] = None
        self._hotkey_ready_event = threading.Event()

        self._mute_until: float = 0.0
        self._speaking_until: float = 0.0
        self._speaking_started: float = 0.0
        self._reply_gen_id: int = 0
        self._barge_count: int = 0
        self._last_barge_ts: float = 0.0
        self._ref_lock = threading.Lock()
        self._ref_chunks: deque = deque()
        self._ref_samples = 0
        self._last_reply_ts: float = 0.0
        self._last_error: Optional[str] = None
        # Local llama-swap/Basalt: bypass the Windows system proxy.
        self._http = httpx.Client(trust_env=False, timeout=60.0)
        # External cloud APIs: go through the system proxy (needed in Russia).
        self._http_proxy = httpx.Client(trust_env=True, timeout=90.0)
        self._hints: list[dict[str, Any]] = []
        self._config_lock = threading.Lock()
        self._last_stt_ms: Optional[int] = None
        self._last_timings: dict[str, Any] = {
            "stt_ms": None,
            "llm_ms": None,
            "tts_ms": None,
            "soundpad_ms": None,
            "total_ms": None,
        }
        self._config: dict[str, Any] = self.load_config()

    def load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if not self.config_path.exists():
            try:
                self.config_path.write_text(
                    json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except Exception:
                pass
            self._config = cfg
            return cfg
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception as e:
            self._last_error = f"ears_config.json read error: {e}"
        # Migrate settings saved by the previous version.
        migrated = False
        if int(cfg.get("context_seconds", 300) or 300) == 120:
            cfg["context_seconds"] = 300
            migrated = True
        if str(cfg.get("system_prompt", "")).startswith("Ты голосовой участник в Discord/игре."):
            cfg["system_prompt"] = DEFAULT_CONFIG["system_prompt"]
            migrated = True
        if str(cfg.get("llm_api_key", "")).strip().lower() == "local" and _is_local_llm_url(str(cfg.get("llm_url", ""))):
            cfg["llm_api_key"] = ""
            migrated = True
        if not cfg.get("vbcable_defaults_v3"):
            # One-time migration: VB-Cable RAM mixer becomes the default output, barge-in on.
            cfg["output_mode"] = "vbcable"
            cfg["barge_in"] = True
            cfg["vbcable_defaults_v3"] = True
            migrated = True
        if not cfg.get("smart_defaults_v2"):
            # One-time migration to the smarter defaults (barge-in, thinking, longer end-of-phrase pause).
            cfg["think_mode"] = True
            if float(cfg.get("silence_seconds", 0.75) or 0.75) <= 0.5:
                cfg["silence_seconds"] = 0.75
            if float(cfg.get("min_utterance_seconds", 0.45) or 0.45) < 0.45:
                cfg["min_utterance_seconds"] = 0.45
            cfg["smart_defaults_v2"] = True
            migrated = True
        sp = str(cfg.get("system_prompt", ""))
        if sp.startswith("Ты — живой, сообразительный участник голосового чата"):
            cfg["system_prompt"] = DEFAULT_CONFIG["system_prompt"]
            migrated = True
        self._config = cfg
        if migrated:
            try:
                self.save_config()
            except Exception:
                pass
        return cfg

    def _mic_raw_sink(self, data: bytes, channels: int, rate: int) -> None:
        tap = self.mic_tap
        if tap is not None and self._output_mode() == "vbcable":
            tap(data, channels, rate)

    def notify_bot_speaking(self, duration_sec: float) -> None:
        now = time.monotonic()
        dur = max(0.0, float(duration_sec or 0.0))
        # Loopback (headphones) stays suppressed while the bot talks, so it never hears itself.
        until = now + dur + 0.6
        if until > self._mute_until:
            self._mute_until = until
        self._speaking_started = now
        self._speaking_until = now + dur + 0.15

    def _is_muted(self) -> bool:
        """Loopback mute (kept name for compatibility)."""
        return time.monotonic() < self._mute_until

    def _is_speaking(self) -> bool:
        return time.monotonic() < self._speaking_until

    def _output_mode(self) -> str:
        m = str(self._config.get("output_mode", "vbcable") or "vbcable").strip().lower()
        return m if m in ("vbcable", "direct", "soundpad") else "vbcable"

    def _barge_enabled(self) -> bool:
        # In Soundpad mode the bot's voice goes out through Soundpad's virtual mic and the
        # echo path is not modelled, so voice barge-in is disabled to avoid self-interrupts.
        if self._output_mode() == "soundpad":
            return False
        return _as_bool(self._config.get("barge_in", True))

    def _mic_muted(self) -> bool:
        # With barge-in the mic keeps listening while the bot speaks.
        if self._barge_enabled():
            return False
        return self._is_speaking() or self._is_muted()

    def _barge_active_for_mic(self) -> bool:
        return self._barge_enabled() and self._is_speaking()

    def _in_barge_grace(self) -> bool:
        return (time.monotonic() - self._speaking_started) < 0.25

    def _barge_min_seconds(self) -> float:
        try:
            return max(0.1, float(self._config.get("barge_in_min_seconds", 0.25)))
        except Exception:
            return 0.25

    def _barge_threshold(self) -> float:
        cfg = self._config
        base = float(cfg.get("rms_threshold", 0.008))
        mult = float(cfg.get("barge_in_rms_multiplier", 1.8))
        floor = float(cfg.get("barge_in_residual_threshold", 0.02))
        return max(base * mult, floor)

    def _push_loopback_ref(self, audio_16k: np.ndarray) -> None:
        with self._ref_lock:
            self._ref_chunks.append((time.monotonic(), audio_16k))
            self._ref_samples += len(audio_16k)
            while self._ref_chunks and self._ref_samples - len(self._ref_chunks[0][1]) > 16000 * 3:
                self._ref_samples -= len(self._ref_chunks.popleft()[1])

    def _echo_residual_rms(self, mic_frame: np.ndarray, t_end: Optional[float] = None) -> float:
        """Mic energy NOT explained by the bot's own playback leaking from the headphones.

        Measured on this PC: while the bot speaks through the headphones, the microphone picks up
        that playback (waveform correlation ~0.98-1.0, mic leads the loopback by ~19 ms, gain ~4x).
        Plain RMS would treat the bot's own voice as an interruption, so we align the loopback
        reference by time, search the best lag (+-), fit a gain and measure the residual.
        """
        mic_rms = float(np.sqrt(np.mean(mic_frame * mic_frame)))
        with self._ref_lock:
            chunks = list(self._ref_chunks)
        if not chunks:
            return mic_rms
        ref = np.concatenate([c for _, c in chunks])
        ref_end_t = chunks[-1][0]
        n = len(mic_frame)
        if t_end is None:
            t_end = time.monotonic()
        # index in ref corresponding to the end of this mic frame
        end_idx = len(ref) - int(round((ref_end_t - t_end) * 16000))
        best = mic_rms
        m = mic_frame - float(np.mean(mic_frame))
        # search shifts from -60 ms to +80 ms around the time-aligned position
        for shift in range(-int(0.06 * 16000), int(0.08 * 16000) + 1, 4):
            end = end_idx + shift
            start = end - n
            if start < 0 or end > len(ref):
                continue
            seg = ref[start:end]
            r = seg - float(np.mean(seg))
            denom = float(np.dot(r, r))
            if denom < 1e-8:
                continue
            g = float(np.dot(m, r)) / denom
            if g <= 0:
                continue
            res = m - g * r
            rr = float(np.sqrt(np.mean(res * res)))
            if rr < best:
                best = rr
        return best

    def _on_barge_in(self, source: str = "voice") -> None:
        self._barge_count += 1
        self._last_barge_ts = time.monotonic()
        self._reply_gen_id += 1
        self._speaking_until = 0.0
        self._mute_until = 0.0
        cb = self.stop_callback
        if cb is not None:
            try:
                cb()
            except Exception as e:
                self._last_error = f"barge-in stop error: {e}"

    def interrupt(self, reason: str = "manual") -> dict[str, Any]:
        """Stop current playback and abandon any in-flight reply."""
        was = self._is_speaking() or self._reply_lock.locked()
        self._reply_gen_id += 1
        self._speaking_until = 0.0
        self._mute_until = 0.0
        cb = self.stop_callback
        if cb is not None:
            try:
                cb()
            except Exception as e:
                self._last_error = f"interrupt stop error: {e}"
        return {"ok": True, "interrupted": was, "reason": reason, "reply_gen_id": self._reply_gen_id}

    def _get_whisper(self):
        cfg = self._config
        model_name = str(cfg.get("whisper_model", "small"))
        device = str(cfg.get("whisper_device", "cpu"))
        compute_type = str(cfg.get("whisper_compute_type", "int8"))
        key = (model_name, device, compute_type)
        with self._whisper_lock:
            if self._whisper is None or self._whisper_key != key:
                from faster_whisper import WhisperModel

                self._whisper = WhisperModel(
                    model_name,
                    device=device,
                    compute_type=compute_type,
                    cpu_threads=8,
                )
                self._whisper_key = key
            return self._whisper

    def _append_utterance(self, source: str, text: str) -> dict[str, Any]:
        label = {"system": "Собеседник", "mic": "Я", "bot": "Бот", "hint": "Подсказка боту"}.get(source, "Бот")
        entry = {
            "ts": time.time(),
            "time_str": time.strftime("%H:%M:%S"),
            "source": source,
            "label": label,
            "text": text,
        }
        with self._buffer_lock:
            self._buffer.append(entry)
        return entry

    def get_context(self, seconds: int = 120, limit: int = 30) -> dict[str, Any]:
        seconds = max(1, int(seconds))
        limit = max(1, min(150, int(limit)))
        cutoff = time.time() - seconds
        with self._buffer_lock:
            items = [e for e in self._buffer if e["ts"] >= cutoff]
        if len(items) > limit:
            items = items[-limit:]
        lines = [f"[{e['time_str']}] [{e['label']}]: {e['text']}" for e in items]
        return {
            "running": self._running,
            "seconds": seconds,
            "count": len(items),
            "items": items,
            "transcript": "\n".join(lines),
        }

    def start(
        self,
        source: str = "both",
        auto_reply: bool = True,
        trigger_words: Optional[list[str]] = None,
        voice: Optional[str] = None,
        reply_mode: Optional[str] = None,
    ) -> dict[str, Any]:
        src = (source or "both").strip().lower()
        if src not in ("both", "system", "mic"):
            raise ValueError("source must be one of: 'both', 'system', 'mic'")

        with self._state_lock:
            if self._running:
                self.stop()

            cfg = self.load_config()
            self._source = src
            self._auto_reply = bool(auto_reply)
            mode = (reply_mode if reply_mode is not None else str(cfg.get("reply_mode", "always"))).strip().lower()
            if mode == "listen":
                mode = "manual"
            if mode not in ("always", "trigger", "manual"):
                raise ValueError("reply_mode must be 'always', 'trigger' or 'manual'")
            self._active_reply_mode = mode
            if mode == "manual":
                self._auto_reply = False
            self._active_triggers = (
                [str(w).strip() for w in trigger_words if str(w).strip()]
                if trigger_words is not None
                else [str(w).strip() for w in cfg.get("trigger_words", []) if str(w).strip()]
            )
            self._active_voice = (voice or str(cfg.get("voice", "eugene"))).strip() or "eugene"
            self._active_devices = {}
            self._device_errors = []
            self._last_error = None
            self._stop_event.clear()

            self._get_whisper()

            if self.before_capture_start is not None:
                try:
                    self.before_capture_start()
                except Exception:
                    pass

            import pyaudiowpatch as pyaudio

            with PA_LOCK:
                pa = pyaudio.PyAudio()
            self._pa = pa
            self._listeners = []

            rms_threshold = float(cfg.get("rms_threshold", 0.008))
            silence_seconds = float(cfg.get("silence_seconds", 0.45))
            min_seconds = float(cfg.get("min_utterance_seconds", 0.5))
            max_seconds = float(cfg.get("max_utterance_seconds", 10.0))

            if src in ("both", "system"):
                try:
                    lb = pa.get_default_wasapi_loopback()
                    listener = _StreamListener(
                        pa=pa,
                        device_info=lb,
                        source_name="system",
                        out_queue=self._audio_queue,
                        is_muted_fn=self._is_muted,
                        rms_threshold=rms_threshold,
                        silence_seconds=silence_seconds,
                        min_seconds=min_seconds,
                        max_seconds=max_seconds,
                        ref_sink=self._push_loopback_ref,
                    )
                    listener.start()
                    self._listeners.append(listener)
                    self._active_devices["system"] = {
                        "index": lb["index"],
                        "name": lb["name"],
                        "channels": int(lb["maxInputChannels"]),
                        "sample_rate": int(round(float(lb["defaultSampleRate"]))),
                    }
                except Exception as e:
                    self._device_errors.append(f"system loopback: {e}")

            if src in ("both", "mic"):
                try:
                    mic = pa.get_default_input_device_info()
                    listener = _StreamListener(
                        pa=pa,
                        device_info=mic,
                        source_name="mic",
                        out_queue=self._audio_queue,
                        is_muted_fn=self._mic_muted,
                        barge=self,
                        raw_sink=self._mic_raw_sink,
                        rms_threshold=rms_threshold,
                        silence_seconds=silence_seconds,
                        min_seconds=min_seconds,
                        max_seconds=max_seconds,
                    )
                    listener.start()
                    self._listeners.append(listener)
                    self._active_devices["mic"] = {
                        "index": mic["index"],
                        "name": mic["name"],
                        "channels": int(mic["maxInputChannels"]),
                        "sample_rate": int(round(float(mic["defaultSampleRate"]))),
                    }
                except Exception as e:
                    self._device_errors.append(f"mic input: {e}")

            if not self._listeners:
                try:
                    with PA_LOCK:
                        pa.terminate()
                except Exception:
                    pass
                self._pa = None
                raise RuntimeError(
                    "Не удалось открыть ни одно аудиоустройство: " + "; ".join(self._device_errors)
                )

            self._running = True
            if self.after_capture_start is not None:
                try:
                    self.after_capture_start()
                except Exception as e:
                    self._device_errors.append(f"mixer: {e}")

            self._worker_thread = threading.Thread(
                target=self._transcribe_loop,
                name="ears-whisper-worker",
                daemon=True,
            )
            self._worker_thread.start()

            self._flush_thread = threading.Thread(
                target=self._flush_loop,
                name="ears-silence-flusher",
                daemon=True,
            )
            self._flush_thread.start()

            self._start_hotkey_thread(str(cfg.get("hotkey", "ctrl+alt+f9")))

            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._state_lock:
            self._stop_event.set()
            self._running = False

            for listener in self._listeners:
                listener.stop()
            self._listeners = []

            if self._pa is not None:
                try:
                    with PA_LOCK:
                        self._pa.terminate()
                except Exception:
                    pass
                self._pa = None

            self._stop_hotkey_thread()

            if self._worker_thread and self._worker_thread.is_alive():
                self._worker_thread.join(timeout=3.0)
            self._worker_thread = None

            if self._flush_thread and self._flush_thread.is_alive():
                self._flush_thread.join(timeout=2.0)
            self._flush_thread = None

            while True:
                try:
                    self._audio_queue.get_nowait()
                except queue.Empty:
                    break

            self._active_devices = {}
            return self.status()

    def status(self) -> dict[str, Any]:
        with self._buffer_lock:
            buf_len = len(self._buffer)
            last_item = self._buffer[-1] if self._buffer else None
        return {
            "running": self._running,
            "listening": self._running,
            "source": self._source if self._running else None,
            "auto_reply": self._auto_reply if self._running else False,
            "reply_mode": (
                (self._active_reply_mode if self._auto_reply else "manual")
                if self._running
                else self._config.get("reply_mode", "always")
            ),
            "trigger_words": self._active_triggers if self._running else self._config.get("trigger_words", []),
            "voice": self._active_voice if self._running else self._config.get("voice", "eugene"),
            "active_devices": dict(self._active_devices),
            "device_errors": list(self._device_errors),
            "whisper_model": self._config.get("whisper_model", "small"),
            "whisper_loaded": self._whisper is not None,
            "hotkey": self._hotkey_spec or self._config.get("hotkey", "ctrl+alt+f9"),
            "hotkey_registered": self._hotkey_registered,
            "hotkey_error": self._hotkey_error,
            "muted_for_self_echo": self._is_muted(),
            "buffered_utterances": buf_len,
            "last_utterance": last_item,
            "config_path": str(self.config_path),
            "last_error": self._last_error,
            "last_timings": dict(self._last_timings),
            **self.public_config(),
        }

    def _flush_loop(self) -> None:
        while not self._stop_event.wait(0.2):
            for listener in list(self._listeners):
                try:
                    listener.check_silence_timeout()
                except Exception:
                    pass

    def _transcribe_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                source, audio_16k = self._audio_queue.get(timeout=0.3)
            except queue.Empty:
                continue

            if self._stop_event.is_set():
                break

            try:
                model = self._get_whisper()
                t_stt = time.perf_counter()
                segments, _info = model.transcribe(
                    audio_16k,
                    language="ru",
                    vad_filter=False,
                    without_timestamps=True,
                    condition_on_previous_text=False,
                    beam_size=int(self._config.get("whisper_beam_size", 2) or 2),
                    initial_prompt=str(self._config.get("whisper_initial_prompt", "") or "") or None,
                )
                text = " ".join(s.text.strip() for s in segments).strip()
                self._last_stt_ms = round((time.perf_counter() - t_stt) * 1000)
                if _is_hallucination(text):
                    continue
                self._append_utterance(source, text)

                if self._auto_reply and source in ("system", "mic"):
                    if self._is_muted() and source == "system":
                        continue
                    if self._is_speaking() and source == "mic" and not self._barge_enabled():
                        continue
                    reason = None
                    if self._active_reply_mode == "always":
                        alnum = re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9]", "", text)
                        if (
                            len(alnum) >= 4
                            and not _is_filler_only(text)
                            and not self._is_echo_of_bot(text)
                            and not self._is_duplicate_auto(text)
                        ):
                            reason = "always"
                    else:
                        matched = _matches_trigger(text, self._active_triggers)
                        if matched is not None and not self._is_echo_of_bot(text):
                            reason = f"trigger:{matched}"
                    if reason is not None:
                        self._last_auto_text = self._norm_text(text)
                        self._last_auto_text_ts = time.monotonic()
                        threading.Thread(
                            target=self._safe_auto_reply,
                            args=(reason,),
                            daemon=True,
                        ).start()
            except Exception as e:
                self._last_error = f"transcribe error: {e}"


    @staticmethod
    def _norm_text(text: str) -> str:
        return re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9]+", "", (text or "").lower())

    def _is_duplicate_auto(self, text: str) -> bool:
        norm = self._norm_text(text)
        if not norm or not self._last_auto_text:
            return False
        if time.monotonic() - self._last_auto_text_ts > 4.0:
            return False
        return norm == self._last_auto_text

    def _is_echo_of_bot(self, text: str) -> bool:
        norm = self._norm_text(text)
        bot = self._norm_text(self._last_bot_text)
        if not norm or not bot:
            return False
        if norm == bot:
            return True
        if len(norm) >= 8 and (norm in bot or bot in norm):
            return True
        return False

    def _safe_auto_reply(self, reason: str) -> None:
        try:
            self.reply_now(reason=reason)
        except Exception as e:
            self._last_error = f"auto_reply ({reason}) error: {e}"

    def _start_hotkey_thread(self, spec: str) -> None:
        self._hotkey_spec = spec
        self._hotkey_registered = False
        self._hotkey_error = None
        self._hotkey_ready_event.clear()

        if not spec or not spec.strip():
            return

        try:
            mods, vk = _parse_hotkey(spec)
        except Exception as e:
            self._hotkey_error = str(e)
            return

        t = threading.Thread(
            target=self._hotkey_loop,
            args=(mods, vk),
            name="ears-hotkey-loop",
            daemon=True,
        )
        self._hotkey_thread = t
        t.start()
        self._hotkey_ready_event.wait(timeout=2.0)

    def _hotkey_loop(self, mods: int, vk: int) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._hotkey_thread_id = int(kernel32.GetCurrentThreadId())
        hotkey_id = 0x50AD

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        ok = bool(user32.RegisterHotKey(None, hotkey_id, mods, vk))
        if not ok:
            err = ctypes.GetLastError()
            self._hotkey_registered = False
            self._hotkey_error = f"RegisterHotKey failed (WinError {err})"
            self._hotkey_ready_event.set()
            return

        self._hotkey_registered = True
        self._hotkey_ready_event.set()

        try:
            while not self._stop_event.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == _WM_HOTKEY and msg.wParam == hotkey_id:
                    threading.Thread(
                        target=self._safe_auto_reply,
                        args=("hotkey",),
                        daemon=True,
                    ).start()
        finally:
            try:
                user32.UnregisterHotKey(None, hotkey_id)
            except Exception:
                pass
            self._hotkey_registered = False
            self._hotkey_thread_id = None

    def _stop_hotkey_thread(self) -> None:
        tid = self._hotkey_thread_id
        if tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, _WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._hotkey_thread and self._hotkey_thread.is_alive():
            self._hotkey_thread.join(timeout=2.0)
        self._hotkey_thread = None
        self._hotkey_registered = False

    def reply_now(
        self,
        prompt: str = "",
        seconds: Optional[int] = None,
        voice: Optional[str] = None,
        reason: str = "manual",
    ) -> dict[str, Any]:
        cfg = self._config
        now = time.monotonic()
        cooldown = float(cfg.get("reply_cooldown_seconds", 2.0))
        barged_recently = (now - self._last_barge_ts) < 15.0
        if reason != "manual" and not barged_recently and (now - self._last_reply_ts) < cooldown:
            return {"ok": False, "skipped": True, "reason": "cooldown"}

        # If a previous reply is still being generated or spoken, a new manual request interrupts it.
        if self._reply_lock.locked() and reason == "manual":
            self.interrupt("superseded")
        if not self._reply_lock.acquire(timeout=8.0):
            return {"ok": False, "skipped": True, "reason": "already_generating"}

        my_gen = self._reply_gen_id
        try:
            if self._output_mode() in ("vbcable", "direct") and self.stream_speak_callback is not None:
                return self._reply_streaming(prompt=prompt, seconds=seconds, voice=voice, reason=reason, my_gen=my_gen)
            gen = self.generate_reply(prompt=prompt, seconds=seconds)
            if not gen.get("ok"):
                return gen
            if my_gen != self._reply_gen_id:
                return {"ok": False, "interrupted": True, "reason": "interrupted", "reply_text": gen["reply_text"]}
            reply_text = gen["reply_text"]
            llm_ms = gen["llm_ms"]
            ctx = {"count": gen["context_count"]}

            use_voice = (voice or self._active_voice or str(cfg.get("voice", "eugene"))).strip()
            speakers = bool(cfg.get("speakers", True))
            mic = bool(cfg.get("mic", True))

            speak_res = self.speak_callback(
                text=reply_text,
                voice=use_voice,
                speakers=speakers,
                mic=mic,
            )
            interrupted = my_gen != self._reply_gen_id or bool(isinstance(speak_res, dict) and speak_res.get("interrupted"))
            self._last_reply_ts = time.monotonic()
            self._last_bot_text = reply_text
            self._append_utterance("bot", reply_text if not interrupted else reply_text + " (перебили)")
            tts_ms = speak_res.get("tts_ms") if isinstance(speak_res, dict) else None
            soundpad_ms = speak_res.get("soundpad_ms") if isinstance(speak_res, dict) else None
            stt_ms = self._last_stt_ms
            parts = [v for v in (stt_ms, llm_ms, tts_ms, soundpad_ms) if isinstance(v, (int, float))]
            self._last_timings = {
                "stt_ms": stt_ms,
                "llm_ms": llm_ms,
                "tts_ms": tts_ms,
                "soundpad_ms": soundpad_ms,
                "total_ms": round(sum(parts)) if parts else None,
            }

            return {
                "ok": True,
                "reason": reason,
                "reply_text": reply_text,
                "interrupted": interrupted,
                "context_count": ctx["count"],
                "speak": speak_res,
                "last_timings": dict(self._last_timings),
            }
        finally:
            self._reply_lock.release()


    # ------------------------------------------------------------------
    # Config (context / persona, think mode, LLM API settings)
    # ------------------------------------------------------------------
    def public_config(self) -> dict[str, Any]:
        cfg = self._config
        key = str(cfg.get("llm_api_key", "") or "")
        with self._buffer_lock:
            hints_count = len(self._hints)
        return {
            "custom_context": str(cfg.get("custom_context", "") or ""),
            "think_mode": _as_bool(cfg.get("think_mode", False)),
            "llm_url": str(cfg.get("llm_url", DEFAULT_CONFIG["llm_url"])),
            "llm_model": str(cfg.get("llm_model", DEFAULT_CONFIG["llm_model"])),
            "llm_is_local": _is_local_llm_url(str(cfg.get("llm_url", DEFAULT_CONFIG["llm_url"]))),
            "has_api_key": bool(key.strip()) and key.strip().lower() != "local",
            "api_key_masked": mask_api_key(key) if key.strip().lower() != "local" else "",
            "context_seconds": int(cfg.get("context_seconds", 300)),
            "context_limit": int(cfg.get("context_limit", 25)),
            "config_reply_mode": str(cfg.get("reply_mode", "always")),
            "config_voice": str(cfg.get("voice", "eugene")),
            "active_hints": hints_count,
            "barge_in": _as_bool(cfg.get("barge_in", True)),
            "output_mode": self._output_mode(),
            "barge_in_effective": self._barge_enabled(),
            "silence_seconds": float(cfg.get("silence_seconds", 0.75)),
            "speaking": self._is_speaking(),
            "barge_in_count": self._barge_count,
        }

    def save_config(self) -> None:
        with self._config_lock:
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.config_path)

    def update_config(self, data: dict[str, Any]) -> dict[str, Any]:
        """Update selected config fields and persist them. Never returns the raw API key."""
        data = dict(data or {})
        cfg = self._config
        changed: list[str] = []

        if _as_bool(data.get("clear_api_key", False)):
            cfg["llm_api_key"] = ""
            changed.append("llm_api_key")
        elif "llm_api_key" in data and data["llm_api_key"] is not None:
            key = str(data["llm_api_key"]).strip()
            if key:
                cfg["llm_api_key"] = key
                changed.append("llm_api_key")

        for field in ("llm_url", "llm_model"):
            if data.get(field) is not None and str(data[field]).strip():
                cfg[field] = str(data[field]).strip()
                changed.append(field)

        if "custom_context" in data and data["custom_context"] is not None:
            cfg["custom_context"] = str(data["custom_context"]).strip()
            changed.append("custom_context")

        if data.get("think_mode") is not None:
            cfg["think_mode"] = _as_bool(data["think_mode"])
            changed.append("think_mode")

        if data.get("barge_in") is not None:
            cfg["barge_in"] = _as_bool(data["barge_in"])
            changed.append("barge_in")

        if data.get("output_mode"):
            om = str(data["output_mode"]).strip().lower()
            if om not in ("vbcable", "direct", "soundpad"):
                raise ValueError("output_mode must be 'vbcable', 'direct' or 'soundpad'")
            cfg["output_mode"] = om
            changed.append("output_mode")
            cb = self.output_mode_changed
            if cb is not None:
                try:
                    cb(om)
                except Exception as e:
                    self._last_error = f"output mode switch: {e}"

        if data.get("voice"):
            cfg["voice"] = str(data["voice"]).strip()
            self._active_voice = cfg["voice"]
            changed.append("voice")

        if data.get("reply_mode"):
            mode = str(data["reply_mode"]).strip().lower()
            if mode == "listen":
                mode = "manual"
            if mode not in ("always", "trigger", "manual"):
                raise ValueError("reply_mode must be 'always', 'trigger' or 'manual'")
            cfg["reply_mode"] = mode
            if self._running:
                if mode == "manual":
                    self._auto_reply = False
                    self._active_reply_mode = "always"
                else:
                    self._auto_reply = True
                    self._active_reply_mode = mode
            changed.append("reply_mode")

        for field in ("context_seconds", "context_limit", "max_tokens"):
            if data.get(field) is not None:
                try:
                    cfg[field] = int(data[field])
                    changed.append(field)
                except Exception:
                    pass

        if data.get("system_prompt"):
            cfg["system_prompt"] = str(data["system_prompt"])
            changed.append("system_prompt")

        if changed:
            self.save_config()
        out = {"ok": True, "changed": changed}
        out.update(self.status())
        return out

    # ------------------------------------------------------------------
    # Director hints (silent ideas / context injected by the user)
    # ------------------------------------------------------------------
    def add_hint(self, text: str) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "Пустая подсказка"}
        entry = self._append_utterance("hint", text)
        with self._buffer_lock:
            self._hints.append(entry)
            if len(self._hints) > 10:
                self._hints = self._hints[-10:]
            n = len(self._hints)
        return {"ok": True, "hint": entry, "active_hints": n, "spoken": False}

    def clear_hints(self) -> dict[str, Any]:
        with self._buffer_lock:
            self._hints = []
            kept = [e for e in self._buffer if e.get("source") != "hint"]
            self._buffer.clear()
            self._buffer.extend(kept)
        return {"ok": True, "active_hints": 0}

    # ------------------------------------------------------------------
    # LLM
    # ------------------------------------------------------------------
    def _build_messages(self, prompt: str = "", seconds: Optional[int] = None) -> tuple[list[dict[str, str]], int]:
        cfg = self._config
        ctx_sec = int(seconds if seconds is not None else cfg.get("context_seconds", 300))
        limit = int(cfg.get("context_limit", 25))
        ctx = self.get_context(seconds=ctx_sec, limit=limit)
        items = list(ctx["items"])

        sys_prompt = str(cfg.get("system_prompt", DEFAULT_CONFIG["system_prompt"]))
        custom = str(cfg.get("custom_context", "") or "").strip()
        if custom:
            sys_prompt += (
                "\n\nПостоянный контекст и роль от владельца (держись этого незаметно, не зачитывай вслух):\n"
                + custom
            )
        with self._buffer_lock:
            hints = list(self._hints)
        if hints:
            sys_prompt += (
                "\n\nАктивные подсказки владельца [Подсказка боту] (учти их в ответе, но не говори, что тебе подсказали):\n"
                + "\n".join(f"- {h['text']}" for h in hints)
            )

        messages: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        for it in items:
            src = it.get("source")
            text = str(it.get("text", "")).strip()
            if not text:
                continue
            if src == "bot":
                role, content = "assistant", text
            elif src == "mic":
                role, content = "user", f"[Я]: {text}"
            elif src == "system":
                role, content = "user", f"[Собеседник]: {text}"
            elif src == "hint":
                role, content = "user", f"[Подсказка боту]: {text}"
            else:
                role, content = "user", text
            # Merge consecutive same-role lines to keep a clean multi-turn dialog.
            if len(messages) > 1 and messages[-1]["role"] == role and role == "user":
                messages[-1]["content"] += "\n" + content
            else:
                messages.append({"role": role, "content": content})

        if len(messages) == 1:
            messages.append({"role": "user", "content": "В голосовом чате пока тишина."})

        tail = "Твоя очередь отвечать следующей репликой [Бот]. Ответь только текстом, который нужно произнести."
        if prompt and prompt.strip():
            tail = f"Дополнительное указание: {prompt.strip()}\n" + tail
        if messages[-1]["role"] == "user":
            messages[-1]["content"] += "\n\n" + tail
        else:
            messages.append({"role": "user", "content": tail})
        return messages, len(items)

    def _llm_request(
        self,
        messages: list[dict[str, str]],
        llm_url: Optional[str] = None,
        llm_model: Optional[str] = None,
        llm_api_key: Optional[str] = None,
        think_mode: Optional[bool] = None,
        max_tokens: Optional[int] = None,
    ) -> tuple[str, int]:
        cfg = self._config
        url = str(llm_url or cfg.get("llm_url") or DEFAULT_CONFIG["llm_url"]).strip().rstrip("/")
        if url.endswith("/chat/completions"):
            url = url[: -len("/chat/completions")]
        model = str(llm_model or cfg.get("llm_model") or DEFAULT_CONFIG["llm_model"]).strip()
        key = str(cfg.get("llm_api_key", "") if llm_api_key is None else llm_api_key).strip()
        think = _as_bool(cfg.get("think_mode", False)) if think_mode is None else bool(think_mode)
        local = _is_local_llm_url(url)

        if max_tokens is None:
            max_tokens = int(cfg.get("think_max_tokens", 400)) if think else int(cfg.get("max_tokens", 180))

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": int(max_tokens),
            "temperature": float(cfg.get("temperature", 0.55)),
        }
        headers = {"Content-Type": "application/json"}
        if local:
            payload["top_p"] = float(cfg.get("top_p", 0.9))
            payload["presence_penalty"] = float(cfg.get("presence_penalty", 0.1))
            if think:
                payload["reasoning_effort"] = "medium"
            else:
                payload["reasoning_effort"] = "none"
                payload["chat_template_kwargs"] = {"enable_thinking": False}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            client = self._http
        else:
            # Clean OpenAI-compatible payload: no llama.cpp-only fields.
            if key:
                headers["Authorization"] = f"Bearer {key}"
            client = self._http_proxy

        t0 = time.perf_counter()
        resp = client.post(f"{url}/chat/completions", headers=headers, json=payload)
        if resp.status_code >= 400:
            detail = resp.text[:400]
            if key:
                detail = detail.replace(key, "***")
            raise RuntimeError(f"LLM HTTP {resp.status_code}: {detail}")
        data = resp.json()
        llm_ms = round((time.perf_counter() - t0) * 1000)
        msg = (data.get("choices") or [{}])[0].get("message", {}) or {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        return str(content), llm_ms


    # ------------------------------------------------------------------
    # Streaming LLM -> sentence-by-sentence TTS
    @staticmethod
    def _split_sentences(buf: str, final: bool = False) -> tuple[list[str], str]:
        out: list[str] = []
        start = 0
        i = 0
        n = len(buf)
        while i < n:
            ch = buf[i]
            seg_len = i + 1 - start
            cut = False
            if ch in ".!?…\n" and seg_len >= 20:
                # don't split decimals like 3.5
                if ch == "." and i + 1 < n and buf[i + 1].isdigit() and i > 0 and buf[i - 1].isdigit():
                    cut = False
                else:
                    cut = True
                    j = i + 1
                    while j < n and buf[j] in ".!?…\"'»)":
                        j += 1
                    i = j - 1
            elif ch in ",—;" and seg_len >= 110:
                cut = True
            if cut:
                piece = buf[start:i + 1].strip()
                if piece:
                    out.append(piece)
                start = i + 1
            i += 1
        rest = buf[start:]
        if final and rest.strip():
            out.append(rest.strip())
            rest = ""
        return out, rest

    def _reply_streaming(self, prompt: str, seconds: Optional[int], voice: Optional[str], reason: str, my_gen: int) -> dict[str, Any]:
        cfg = self._config
        messages, count = self._build_messages(prompt=prompt, seconds=seconds)
        url = str(cfg.get("llm_url") or DEFAULT_CONFIG["llm_url"]).strip().rstrip("/")
        if url.endswith("/chat/completions"):
            url = url[: -len("/chat/completions")]
        model = str(cfg.get("llm_model") or DEFAULT_CONFIG["llm_model"]).strip()
        key = str(cfg.get("llm_api_key", "") or "").strip()
        think = _as_bool(cfg.get("think_mode", False))
        local = _is_local_llm_url(url)
        max_tokens = int(cfg.get("think_max_tokens", 400)) if think else int(cfg.get("max_tokens", 180))
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": float(cfg.get("temperature", 0.55)),
            "stream": True,
        }
        headers = {"Content-Type": "application/json"}
        if key and key.lower() != "local":
            headers["Authorization"] = f"Bearer {key}"
        if local:
            payload["top_p"] = float(cfg.get("top_p", 0.9))
            payload["presence_penalty"] = float(cfg.get("presence_penalty", 0.1))
            if think:
                payload["reasoning_effort"] = "medium"
            else:
                payload["reasoning_effort"] = "none"
                payload["chat_template_kwargs"] = {"enable_thinking": False}
            client = self._http
        else:
            client = self._http_proxy

        use_voice = (voice or self._active_voice or str(cfg.get("voice", "eugene"))).strip()
        speakers = bool(cfg.get("speakers", True))
        session = self.stream_speak_callback(action="begin", voice=use_voice, speakers=speakers)

        t0 = time.perf_counter()
        content = ""
        pending = ""
        spoken: list[str] = []
        tts_total = 0.0
        first_audio_ms: Optional[int] = None
        interrupted = False
        in_think_tag = False
        err: Optional[str] = None

        def handle(sentence: str) -> bool:
            nonlocal tts_total, first_audio_ms
            if my_gen != self._reply_gen_id:
                return False
            clean = _clean_for_tts(sentence)
            if not clean:
                return True
            ts = time.perf_counter()
            res = self.stream_speak_callback(action="sentence", session=session, text=clean, voice=use_voice, speakers=speakers)
            tts_total += (time.perf_counter() - ts) * 1000
            if first_audio_ms is None:
                first_audio_ms = round((time.perf_counter() - t0) * 1000)
            spoken.append(clean)
            if isinstance(res, dict) and res.get("interrupted"):
                return False
            return my_gen == self._reply_gen_id

        try:
            with client.stream("POST", f"{url}/chat/completions", headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    detail = resp.read().decode("utf-8", "replace")[:400]
                    raise RuntimeError(f"LLM HTTP {resp.status_code}: {detail}")
                for line in resp.iter_lines():
                    if my_gen != self._reply_gen_id:
                        interrupted = True
                        break
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece is None and "text" in choices[0]:
                        piece = choices[0].get("text")
                    if isinstance(piece, list):
                        piece = "".join(str(p.get("text", "")) for p in piece if isinstance(p, dict))
                    if not piece:
                        continue  # reasoning_content and empty deltas are ignored
                    piece = str(piece)
                    # strip <think>...</think> if a model puts reasoning into content
                    if "<think>" in piece:
                        in_think_tag = True
                        piece = piece.split("<think>", 1)[0]
                    if in_think_tag:
                        if "</think>" in piece:
                            in_think_tag = False
                            piece = piece.split("</think>", 1)[1]
                        else:
                            continue
                    content += piece
                    pending += piece
                    sents, pending = self._split_sentences(pending)
                    for snt in sents:
                        if not handle(snt):
                            interrupted = True
                            break
                    if interrupted:
                        break
        except Exception as e:
            if my_gen != self._reply_gen_id:
                interrupted = True
            else:
                err = str(e)
                self._last_error = f"LLM stream error: {e}"
        llm_ms = round((time.perf_counter() - t0) * 1000)

        if not interrupted and my_gen != self._reply_gen_id:
            interrupted = True
        if not interrupted and pending.strip():
            if not handle(pending):
                interrupted = my_gen != self._reply_gen_id

        # wait for playback to finish (unless interrupted)
        if not interrupted:
            try:
                res = self.stream_speak_callback(action="wait", session=session, gen_check=lambda: my_gen == self._reply_gen_id)
                if isinstance(res, dict) and res.get("interrupted"):
                    interrupted = True
            except Exception as e:
                self._last_error = f"playback wait: {e}"
        if interrupted:
            try:
                self.stream_speak_callback(action="abort", session=session)
            except Exception:
                pass

        reply_text = " ".join(spoken).strip() or _clean_for_tts(content)
        total_ms = round((time.perf_counter() - t0) * 1000)
        if not spoken and err:
            return {"ok": False, "error": err}
        if reply_text:
            self._last_reply_ts = time.monotonic()
            self._last_bot_text = reply_text
            self._append_utterance("bot", reply_text if not interrupted else reply_text + " (перебили)")
        stt_ms = self._last_stt_ms
        self._last_timings = {
            "stt_ms": stt_ms,
            "llm_ms": llm_ms,
            "tts_ms": round(tts_total) if spoken else None,
            "first_audio_ms": first_audio_ms,
            "soundpad_ms": 0,
            "total_ms": total_ms,
            "streamed": True,
        }
        return {
            "ok": bool(spoken) or interrupted,
            "reason": reason,
            "reply_text": reply_text,
            "interrupted": interrupted,
            "context_count": count,
            "streamed": True,
            "last_timings": dict(self._last_timings),
        }

    def generate_reply(self, prompt: str = "", seconds: Optional[int] = None) -> dict[str, Any]:
        """Ask the LLM for the next spoken line without speaking it."""
        messages, count = self._build_messages(prompt=prompt, seconds=seconds)
        try:
            raw, llm_ms = self._llm_request(messages)
        except Exception as e:
            self._last_error = f"LLM error: {e}"
            return {"ok": False, "error": str(e)}
        reply_text = _clean_for_tts(raw)
        if not reply_text:
            return {"ok": False, "error": "LLM returned empty reply"}
        return {
            "ok": True,
            "reply_text": reply_text,
            "llm_ms": llm_ms,
            "context_count": count,
            "think_mode": _as_bool(self._config.get("think_mode", False)),
        }

    def preview(self, prompt: str = "", seconds: Optional[int] = None) -> dict[str, Any]:
        """Dry run: generate a reply without Soundpad playback and without touching the buffer."""
        gen = self.generate_reply(prompt=prompt, seconds=seconds)
        if gen.get("ok"):
            messages, _ = self._build_messages(prompt=prompt, seconds=seconds)
            gen["messages"] = messages
        return gen

    def test_llm(
        self,
        llm_url: Optional[str] = None,
        llm_model: Optional[str] = None,
        llm_api_key: Optional[str] = None,
    ) -> dict[str, Any]:
        key = None
        if llm_api_key is not None and str(llm_api_key).strip():
            key = str(llm_api_key).strip()
        messages = [
            {"role": "system", "content": "Отвечай очень коротко."},
            {"role": "user", "content": "Ответь одним словом: ок"},
        ]
        try:
            raw, llm_ms = self._llm_request(
                messages,
                llm_url=llm_url or None,
                llm_model=llm_model or None,
                llm_api_key=key,
                think_mode=False,
                max_tokens=20,
            )
        except Exception as e:
            return {"ok": False, "error": str(e)}
        url = str(llm_url or self._config.get("llm_url"))
        return {
            "ok": True,
            "latency_ms": llm_ms,
            "reply": _clean_for_tts(raw) or raw.strip(),
            "llm_url": url,
            "via_proxy": not _is_local_llm_url(url),
        }

    def clear(self) -> dict[str, Any]:
        with self._buffer_lock:
            self._buffer.clear()
            self._hints = []
        return {"ok": True, "cleared": True, "buffered_utterances": 0, "active_hints": 0}

    def chat(self, text: str, voice: Optional[str] = None, speak: bool = True) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "Пустой текст"}
        self._append_utterance("mic", text)
        if self._is_speaking() or self._reply_lock.locked():
            self.interrupt("chat")
        if speak:
            return self.reply_now(prompt="", voice=voice, reason="manual")
        if not self._reply_lock.acquire(blocking=False):
            return {"ok": False, "skipped": True, "reason": "already_generating"}
        try:
            gen = self.generate_reply()
        finally:
            self._reply_lock.release()
        if gen.get("ok"):
            self._last_bot_text = gen["reply_text"]
            self._append_utterance("bot", gen["reply_text"])
            self._last_timings = dict(self._last_timings, llm_ms=gen["llm_ms"], tts_ms=None, soundpad_ms=None)
            gen["spoken"] = False
        return gen

    def preload(self) -> None:
        try:
            self._get_whisper()
        except Exception as e:
            self._last_error = f"whisper preload: {e}"
