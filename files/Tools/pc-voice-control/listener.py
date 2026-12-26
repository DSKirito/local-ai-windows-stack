from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wintypes
import logging
import queue
import re
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel

from audio_lock import PA_LOCK, is_self_audio_active
from config import ConfigManager
from tools import VK_MAP

log = logging.getLogger("pcvc.listener")

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

CONFIRM_WORDS = {
    "да", "подтверждаю", "давай", "выполняй", "ок", "окей",
    "согласен", "можно", "делай", "ага", "угу", "yes", "конечно",
}
CANCEL_WORDS = {
    "нет", "отмена", "отмени", "стой", "не надо", "отбой",
    "стоп", "cancel", "no", "не", "ненадо",
}
SKIP_MIC_SUBSTRINGS = ("loopback", "cable", "stereo mix", "стерео микшер", "virtual", "vb-audio")


def _parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in hotkey_str.replace(" ", "").split("+") if p.strip()]
    mods = MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p in ("alt", "menu"):
            mods |= MOD_ALT
        elif p in ("shift",):
            mods |= MOD_SHIFT
        elif p in ("win", "super", "cmd"):
            mods |= MOD_WIN
        elif p in VK_MAP:
            vk = VK_MAP[p]
    return mods, vk


def _resample_to_16k(audio: np.ndarray, src_sr: int) -> np.ndarray:
    if src_sr == 16000 or audio.size == 0:
        return audio.astype(np.float32, copy=False)
    dst_len = int(round(len(audio) * 16000 / src_sr))
    if dst_len <= 0:
        return np.zeros(0, dtype=np.float32)
    x_old = np.linspace(0.0, 1.0, len(audio), endpoint=False)
    x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


def _list_physical_mic_candidates(preferred: str = "") -> list[tuple[int, str, int, str]]:
    """Return ranked physical mic candidates (index, name, sr, hostapi). Never loopback/CABLE/WDM-KS."""
    with PA_LOCK:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        try:
            default_in = int(sd.default.device[0])
        except Exception:
            default_in = None

    def ha_name(d: dict) -> str:
        return hostapis[d["hostapi"]]["name"]

    def is_valid_mic(d: dict) -> bool:
        if d.get("max_input_channels", 0) <= 0:
            return False
        if "wdm-ks" in ha_name(d).lower():
            return False
        low = d.get("name", "").lower()
        return not any(bad in low for bad in SKIP_MIC_SUBSTRINGS)

    def api_priority(d: dict) -> int:
        h = ha_name(d).lower()
        if "wasapi" in h:
            return 0
        if "directsound" in h:
            return 1
        if "mme" in h:
            return 2
        return 3

    ordered: list[tuple[int, dict]] = []
    seen: set[int] = set()

    def add_group(items: list[tuple[int, dict]]) -> None:
        items.sort(key=lambda x: api_priority(x[1]))
        for i, d in items:
            if i not in seen:
                seen.add(i)
                ordered.append((i, d))

    if preferred:
        pref_low = preferred.lower()
        add_group([(i, d) for i, d in enumerate(devices) if is_valid_mic(d) and pref_low in d["name"].lower()])

    if default_in is not None and 0 <= default_in < len(devices):
        d = devices[default_in]
        if is_valid_mic(d):
            add_group([(int(default_in), d)])

    add_group([(i, d) for i, d in enumerate(devices) if is_valid_mic(d)])
    return [(i, d["name"], int(d["default_samplerate"]), ha_name(d)) for i, d in ordered]


class GlobalHotkey:
    """Win32 RegisterHotKey listener on a dedicated zero-CPU message thread."""

    def __init__(self, on_trigger: Callable[[], None]):
        self.on_trigger = on_trigger
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._hotkey_str: str = ""
        self.registered: bool = False
        self.error: str = ""
        self._ready = threading.Event()
        self._lock = threading.Lock()

    def start(self, hotkey_str: str) -> bool:
        with self._lock:
            self.stop()
            self._hotkey_str = hotkey_str
            self.registered = False
            self.error = ""
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, args=(hotkey_str,), daemon=True, name="pcvc-hotkey")
            self._thread.start()
            self._ready.wait(timeout=2.0)
            return self.registered

    def stop(self) -> None:
        tid = self._thread_id
        if tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = None
        self.registered = False

    def _run(self, hotkey_str: str) -> None:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        self._thread_id = k32.GetCurrentThreadId()
        mods, vk = _parse_hotkey(hotkey_str)
        if vk == 0:
            self.error = f"Неверный хоткей: {hotkey_str}"
            self._ready.set()
            return
        ok = bool(u32.RegisterHotKey(None, 1, mods, vk))
        if not ok:
            self.error = f"Не удалось зарегистрировать хоткей {hotkey_str} (возможно занят)"
            self._ready.set()
            return
        self.registered = True
        self._ready.set()
        log.info("Registered global hotkey: %s", hotkey_str)
        msg = wintypes.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == 1:
                    try:
                        self.on_trigger()
                    except Exception as e:
                        log.warning("Hotkey callback error: %s", e)
        finally:
            try:
                u32.UnregisterHotKey(None, 1)
            except Exception:
                pass


class VoiceListener:
    def __init__(
        self,
        config: ConfigManager,
        on_command: Callable[[str, str], None],
        on_confirm_voice: Callable[[bool], None],
        has_pending_confirm: Callable[[], bool],
        on_wake_armed: Callable[[], None],
    ):
        self.config = config
        self.on_command = on_command
        self.on_confirm_voice = on_confirm_voice
        self.has_pending_confirm = has_pending_confirm
        self.on_wake_armed = on_wake_armed

        self._whisper: Optional[WhisperModel] = None
        self._whisper_lock = threading.Lock()
        self.whisper_loaded = False

        self._stream: Optional[sd.InputStream] = None
        self._audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=250)
        self._stop_evt = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._ctrl_lock = threading.RLock()

        self.listening = False
        self.mic_name = ""
        self.mic_index: Optional[int] = None
        self.mic_sr = 16000
        self.last_error = ""
        self.armed_until = 0.0
        self.last_heard = ""
        self.last_stt_ms = 0

    def load_whisper(self) -> bool:
        with self._whisper_lock:
            if self._whisper is not None:
                return True
            try:
                self._whisper = WhisperModel(
                    "small",
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=8,
                    local_files_only=True,
                )
                self.whisper_loaded = True
                log.info("faster-whisper-small loaded from local cache")
                return True
            except Exception:
                try:
                    self._whisper = WhisperModel(
                        "small",
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=8,
                        local_files_only=False,
                    )
                    self.whisper_loaded = True
                    log.info("faster-whisper-small loaded")
                    return True
                except Exception as e:
                    self.last_error = f"Ошибка загрузки Whisper: {e}"
                    log.exception("Failed to load Whisper")
                    return False

    def arm(self, seconds: Optional[float] = None) -> None:
        dur = float(seconds if seconds is not None else self.config.get("active_window_sec", 7.0))
        self.armed_until = time.time() + dur
        try:
            self.on_wake_armed()
        except Exception:
            pass

    def is_armed(self) -> bool:
        return time.time() < self.armed_until

    def start(self) -> bool:
        with self._ctrl_lock:
            if self.listening:
                return True
            self.last_error = ""
            if not self.whisper_loaded and not self.load_whisper():
                return False

            cands = _list_physical_mic_candidates(str(self.config.get("mic_device", "") or ""))
            if not cands:
                self.last_error = "Не найден физический микрофон"
                return False

            self._stop_evt.clear()
            while not self._audio_q.empty():
                try:
                    self._audio_q.get_nowait()
                except queue.Empty:
                    break

            def _cb(indata, _frames, _time_info, status) -> None:
                if self._stop_evt.is_set():
                    return
                mono = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
                try:
                    self._audio_q.put_nowait(mono)
                except queue.Full:
                    try:
                        self._audio_q.get_nowait()
                        self._audio_q.put_nowait(mono)
                    except Exception:
                        pass

            last_err = ""
            opened = False
            for idx, name, sr, api in cands:
                frame_samples = max(256, int(sr * 0.05))
                try:
                    with PA_LOCK:
                        stream = sd.InputStream(
                            device=idx,
                            samplerate=sr,
                            channels=1,
                            dtype="float32",
                            blocksize=frame_samples,
                            callback=_cb,
                        )
                        stream.start()
                    self._stream = stream
                    self.mic_index = idx
                    self.mic_name = f"{name} [{api}]"
                    self.mic_sr = sr
                    opened = True
                    break
                except Exception as e:
                    last_err = f"{name} [{api}]: {e}"
                    log.warning("Mic candidate [%d] %s [%s] failed: %s", idx, name, api, e)

            if not opened:
                self.last_error = f"Не удалось открыть микрофон: {last_err}"
                self._stream = None
                return False

            self.listening = True
            self._worker = threading.Thread(target=self._loop, daemon=True, name="pcvc-vad")
            self._worker.start()
            log.info("Listening on physical mic [%d] %s @ %d Hz", idx, name, sr)
            return True

    def stop(self) -> None:
        with self._ctrl_lock:
            self._stop_evt.set()
            stream = self._stream
            self._stream = None
            if stream is not None:
                with PA_LOCK:
                    try:
                        stream.stop()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass
            if self._worker and self._worker.is_alive():
                self._worker.join(timeout=2.0)
            self._worker = None
            self.listening = False
            self.armed_until = 0.0

    def _loop(self) -> None:
        frame_sec = 0.05
        pre_roll = collections.deque(maxlen=8)  # 0.4s pre-roll
        noise_floor = 0.008
        calibrated = 0
        speaking = False
        speech_frames: list[np.ndarray] = []
        silence_frames = 0
        max_frames = int(14.0 / frame_sec)

        while not self._stop_evt.is_set():
            try:
                frame = self._audio_q.get(timeout=0.15)
            except queue.Empty:
                continue

            if is_self_audio_active(0.30):
                # Discard frames while assistant speaks or chimes
                speaking = False
                speech_frames.clear()
                silence_frames = 0
                pre_roll.clear()
                continue

            rms = float(np.sqrt(np.mean(frame * frame)))

            if not speaking:
                pre_roll.append(frame)
                if calibrated < 10:
                    noise_floor = 0.7 * noise_floor + 0.3 * max(rms, 0.003)
                    calibrated += 1
                    continue
                mult = float(self.config.get("vad_threshold_mult", 2.6))
                thresh = max(0.012, min(0.09, noise_floor * mult))
                if rms > thresh:
                    speaking = True
                    speech_frames = list(pre_roll)
                    silence_frames = 0
                else:
                    noise_floor = 0.96 * noise_floor + 0.04 * max(rms, 0.003)
            else:
                speech_frames.append(frame)
                mult = float(self.config.get("vad_threshold_mult", 2.6))
                thresh = max(0.010, min(0.08, noise_floor * (mult * 0.75)))
                if rms < thresh:
                    silence_frames += 1
                else:
                    silence_frames = 0

                sil_limit = int(float(self.config.get("vad_silence_sec", 0.75)) / frame_sec)
                if silence_frames >= sil_limit or len(speech_frames) >= max_frames:
                    audio = np.concatenate(speech_frames)
                    speaking = False
                    speech_frames = []
                    silence_frames = 0
                    min_samples = int(self.mic_sr * float(self.config.get("vad_min_speech_sec", 0.25)))
                    if len(audio) >= min_samples:
                        self._handle_utterance(audio)

    def _transcribe(self, audio: np.ndarray) -> str:
        if self._whisper is None:
            return ""
        pcm16 = _resample_to_16k(audio, self.mic_sr)
        if pcm16.size < 1600:
            return ""
        t0 = time.perf_counter()
        prompt = self.config.build_whisper_prompt()
        with self._whisper_lock:
            segments, _info = self._whisper.transcribe(
                pcm16,
                language="ru",
                beam_size=2,
                vad_filter=True,
                initial_prompt=prompt,
                condition_on_previous_text=False,
            )
            text = " ".join(s.text.strip() for s in segments if s.text.strip()).strip()
        self.last_stt_ms = round((time.perf_counter() - t0) * 1000)
        return text

    def _handle_utterance(self, audio: np.ndarray) -> None:
        try:
            text = self._transcribe(audio)
        except Exception as e:
            log.warning("STT error: %s", e)
            return
        if not text:
            return
        # Filter common Whisper silence hallucinations
        low_clean = re.sub(r"[^\wа-яё\s]+", "", text.lower()).strip()
        if not low_clean or low_clean in ("субтитры", "продолжение следует", "спасибо за просмотр"):
            return

        self.last_heard = text
        log.info("Heard (%d ms): %s", self.last_stt_ms, text)

        # 1. Pending risky action confirmation (no wake word required!)
        if self.has_pending_confirm():
            tokens = set(low_clean.split())
            if low_clean in CANCEL_WORDS or tokens & CANCEL_WORDS:
                self.on_confirm_voice(False)
                return
            if low_clean in CONFIRM_WORDS or tokens & CONFIRM_WORDS:
                self.on_confirm_voice(True)
                return
            # Ignore unrelated chatter while waiting for confirmation
            return

        # 2. Armed active window (from hotkey or wake word alone)
        if self.is_armed():
            self.armed_until = 0.0
            # Strip wake word if user repeated it
            matched, rest = self.config.match_wake_word(text)
            cmd = rest if (matched and rest) else text
            self.on_command(cmd, "voice_armed")
            return

        # 3. Idle: check wake word
        matched, rest = self.config.match_wake_word(text)
        if not matched:
            return
        if rest and len(re.sub(r"[^\wа-яё]+", "", rest)) >= 2:
            self.on_command(rest, "voice_wake")
        else:
            # Wake word alone -> chime & open active listening window
            self.arm()
