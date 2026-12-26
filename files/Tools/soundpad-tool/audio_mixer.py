"""
VBCableMixer: real-time in-RAM mixer.

* microphone frames (fed from ears.py capture callback, or a fallback input
  stream when ears are not running) are passed continuously to
  "CABLE Input (VB-Audio Virtual Cable)" so Discord/games hear the user.
* Bot PCM (Silero, 48 kHz mono) is mixed on top of the mic for CABLE Input,
  and sent alone (no mic sidetone) to the user's headphones.
* stop_bot() drops only the bot audio; mic pass-through is never interrupted.

Only standard PyAudio/WASAPI streams are opened. No default devices, volumes or
drivers are changed. No files are written.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Any, Optional

import numpy as np
from pa_lock import PA_LOCK
from scipy.signal import resample_poly

BLOCK_SEC = 0.02  # 20 ms blocks


def _find_output(pa: Any, name_part: str, host_api_name: str = "WASAPI") -> Optional[dict]:
    fallback = None
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d.get("maxOutputChannels", 0) <= 0 or d.get("isLoopbackDevice"):
            continue
        if name_part.lower() not in str(d.get("name", "")).lower():
            continue
        api = pa.get_host_api_info_by_index(d["hostApi"])["name"]
        if host_api_name.lower() in api.lower():
            return d
        if fallback is None:
            fallback = d
    return fallback


def _find_input(pa: Any, name_part: str) -> Optional[dict]:
    fallback = None
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d.get("maxInputChannels", 0) <= 0 or d.get("isLoopbackDevice"):
            continue
        if name_part.lower() not in str(d.get("name", "")).lower():
            continue
        api = pa.get_host_api_info_by_index(d["hostApi"])["name"]
        if "wasapi" in api.lower():
            return d
        if fallback is None:
            fallback = d
    return fallback


class _Resampler:
    """Streaming linear resampler with carry-over (good enough for voice)."""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.src = int(src_rate)
        self.dst = int(dst_rate)
        self.pos = 0.0
        self.buf = np.zeros(0, dtype=np.float32)

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.src == self.dst:
            return x
        self.buf = np.concatenate([self.buf, x]) if len(self.buf) else x.copy()
        if len(self.buf) < 2:
            return np.zeros(0, dtype=np.float32)
        step = self.src / self.dst
        n_out = int(math.floor((len(self.buf) - 1 - self.pos) / step)) + 1
        if n_out <= 0:
            return np.zeros(0, dtype=np.float32)
        idx = self.pos + step * np.arange(n_out)
        out = np.interp(idx, np.arange(len(self.buf)), self.buf).astype(np.float32)
        self.pos = idx[-1] + step
        drop = int(math.floor(self.pos))
        if drop > 0:
            self.buf = self.buf[drop:]
            self.pos -= drop
        return out


class VBCableMixer:
    def __init__(self, cable_name: str = "CABLE Input (VB-Audio Virtual Cable)",
                 headphones_name: str = "",
                 mic_name: str = "") -> None:
        self.cable_name = cable_name
        self.headphones_name = headphones_name
        self.mic_name = mic_name

        self._lock = threading.Lock()
        self._mic_buf = np.zeros(0, dtype=np.float32)     # mic audio at cable rate
        self._bot_cable = np.zeros(0, dtype=np.float32)   # bot audio at cable rate
        self._bot_phones = np.zeros(0, dtype=np.float32)  # bot audio at phones rate
        self._mic_rs: Optional[_Resampler] = None
        self._mic_rs_rate = 0
        self._bot_rs_cable: Optional[_Resampler] = None
        self._bot_rs_phones: Optional[_Resampler] = None

        self._pa = None
        self._cable_stream = None
        self._phones_stream = None
        self._fallback_stream = None
        self._fallback_reader: Optional[threading.Thread] = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._running = False
        self.errors: list[str] = []
        self.devices: dict[str, Any] = {}
        self._last_feed_ts = 0.0
        self._bot_gen = 0
        self.last_stop_latency_ms: Optional[float] = None
        self.mic_blocks_written = 0
        self.bot_blocks_written = 0
        self._ears_running_fn = None

    # ---------------- lifecycle ----------------
    def start(self, ears_running_fn=None) -> dict[str, Any]:
        import pyaudiowpatch as pyaudio

        if self._running:
            return self.status()
        self._ears_running_fn = ears_running_fn
        self.errors = []
        self._stop.clear()
        PA_LOCK.acquire()
        try:
            self._start_locked(ears_running_fn)
        finally:
            PA_LOCK.release()
        return self.status()

    def _start_locked(self, ears_running_fn=None) -> None:
        import pyaudiowpatch as pyaudio

        self._pa = pyaudio.PyAudio()
        cable = _find_output(self._pa, "CABLE Input (VB-Audio")
        phones = _find_output(self._pa, self.headphones_name) if self.headphones_name else None
        if phones is None:
            try:
                phones = self._pa.get_default_output_device_info()
            except Exception:
                phones = None
        if cable is None:
            self.errors.append("CABLE Input (VB-Audio Virtual Cable) не найден")
        else:
            try:
                rate = int(round(float(cable["defaultSampleRate"])))
                ch = min(2, int(cable["maxOutputChannels"]))
                self._cable_stream = self._pa.open(
                    format=pyaudio.paFloat32, channels=ch, rate=rate, output=True,
                    output_device_index=int(cable["index"]),
                    frames_per_buffer=int(rate * BLOCK_SEC),
                )
                self.devices["cable"] = {"index": int(cable["index"]), "name": cable["name"], "rate": rate, "channels": ch}
            except Exception as e:
                self.errors.append(f"CABLE Input: {e}")
                self._cable_stream = None
        if phones is not None:
            try:
                rate = int(round(float(phones["defaultSampleRate"])))
                ch = min(2, int(phones["maxOutputChannels"]))
                self._phones_stream = self._pa.open(
                    format=pyaudio.paFloat32, channels=ch, rate=rate, output=True,
                    output_device_index=int(phones["index"]),
                    frames_per_buffer=int(rate * BLOCK_SEC),
                )
                self.devices["headphones"] = {"index": int(phones["index"]), "name": phones["name"], "rate": rate, "channels": ch}
            except Exception as e:
                self.errors.append(f"headphones: {e}")
                self._phones_stream = None
        self._running = self._cable_stream is not None or self._phones_stream is not None
        if self._cable_stream is not None:
            t = threading.Thread(target=self._cable_loop, name="vbcable-mix", daemon=True)
            t.start()
            self._threads.append(t)
        if self._phones_stream is not None:
            t = threading.Thread(target=self._phones_loop, name="vbcable-phones", daemon=True)
            t.start()
            self._threads.append(t)
        t = threading.Thread(target=self._fallback_watch, name="vbcable-mic-fallback", daemon=True)
        t.start()
        self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._running = False
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=3.0)
        self._threads = []
        # Output loops exit within one ~20 ms block; never close a stream a thread still writes to.
        self._close_fallback()
        with PA_LOCK:
            for s in (self._cable_stream, self._phones_stream):
                if s is not None:
                    try:
                        s.stop_stream()
                        s.close()
                    except Exception:
                        pass
            self._cable_stream = None
            self._phones_stream = None
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None

    # ---------------- mic feed ----------------
    def feed_mic(self, pcm_int16: bytes, channels: int, rate: int) -> None:
        """Called from the ears microphone capture callback with native frames."""
        if not self._running:
            return
        self._last_feed_ts = time.monotonic()
        self._push_mic(pcm_int16, channels, rate)

    def _push_mic(self, pcm_int16: bytes, channels: int, rate: int) -> None:
        a = np.frombuffer(pcm_int16, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            n = (len(a) // channels) * channels
            a = a[:n].reshape(-1, channels).mean(axis=1)
        cable_rate = self.devices.get("cable", {}).get("rate", 48000)
        with self._lock:
            if self._mic_rs is None or self._mic_rs_rate != int(rate):
                self._mic_rs = _Resampler(int(rate), int(cable_rate))
                self._mic_rs_rate = int(rate)
            out = self._mic_rs.process(a)
            if len(out):
                self._mic_buf = np.concatenate([self._mic_buf, out])
                max_len = int(cable_rate * 0.2)  # keep pass-through latency low
                if len(self._mic_buf) > max_len:
                    self._mic_buf = self._mic_buf[-max_len:]

    def _fallback_watch(self) -> None:
        """If ears are not feeding the mic (listening stopped), capture the default microphone directly."""
        while not self._stop.wait(0.5):
            ears_on = bool(self._ears_running_fn()) if self._ears_running_fn else False
            stale = (time.monotonic() - self._last_feed_ts) > 1.0
            if (not ears_on) and stale and self._fallback_stream is None and self._cable_stream is not None:
                self._open_fallback()
            elif (ears_on or not stale) and self._fallback_stream is not None and not ears_on:
                pass
            if ears_on and self._fallback_stream is not None:
                self._close_fallback()

    def _open_fallback(self) -> None:
        import pyaudiowpatch as pyaudio

        # Blocking reads in a thread: WASAPI input callbacks fail (-9999) when WASAPI
        # output streams are already open from other threads.
        try:
            dev = _find_input(self._pa, self.mic_name) if self.mic_name else None
            if dev is None:
                try:
                    dev = self._pa.get_default_input_device_info()
                except Exception:
                    dev = None
            if dev is None:
                return
            ch = int(dev["maxInputChannels"])
            rate = int(round(float(dev["defaultSampleRate"])))
            frames = max(128, int(rate * BLOCK_SEC))
            with PA_LOCK:
                stream = self._pa.open(
                    format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                    input_device_index=int(dev["index"]), frames_per_buffer=frames,
                )
            self._fallback_stream = stream
            self.devices["mic_fallback"] = {"index": int(dev["index"]), "name": dev["name"], "rate": rate, "channels": ch}

            def reader():
                # Poll instead of blocking in read(): the stream can then be closed only
                # after this thread has exited, never while it sits inside read().
                while self._fallback_stream is stream and not self._stop.is_set():
                    try:
                        avail = stream.get_read_available()
                        if avail < frames:
                            time.sleep(0.005)
                            continue
                        data = stream.read(frames, exception_on_overflow=False)
                        self._push_mic(data, ch, rate)
                    except Exception:
                        break

            t = threading.Thread(target=reader, name="vbcable-mic-reader", daemon=True)
            self._fallback_reader = t
            t.start()
        except Exception as e:
            msg = f"mic fallback: {e}"
            if not self.errors or self.errors[-1] != msg:
                self.errors.append(msg)
            self._fallback_stream = None

    def _close_fallback(self) -> None:
        s = self._fallback_stream
        self._fallback_stream = None  # tells the reader loop to exit
        t = self._fallback_reader
        self._fallback_reader = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3.0)
        if s is not None:
            if t is not None and t.is_alive():
                # Reader still inside PortAudio: leaking the stream is safer than crashing.
                self.errors.append("mic fallback reader did not exit; stream left open")
            else:
                with PA_LOCK:
                    try:
                        s.stop_stream()
                        s.close()
                    except Exception:
                        pass
        self.devices.pop("mic_fallback", None)

    # ---------------- bot audio ----------------
    def bot_generation(self) -> int:
        with self._lock:
            return self._bot_gen

    def enqueue_bot(self, pcm: np.ndarray, rate: int = 48000, gen: Optional[int] = None) -> bool:
        """Queue bot audio. If gen is given and stop_bot() ran since, the audio is dropped."""
        """Queue bot audio (float32 mono -1..1 or int16)."""
        x = np.asarray(pcm)
        if x.dtype == np.int16:
            x = x.astype(np.float32) / 32768.0
        x = x.astype(np.float32, copy=False).reshape(-1)
        with self._lock:
            if gen is not None and gen != self._bot_gen:
                return False
            if self._cable_stream is not None:
                crate = self.devices["cable"]["rate"]
                if self._bot_rs_cable is None or getattr(self._bot_rs_cable, "src", None) != int(rate):
                    self._bot_rs_cable = _Resampler(int(rate), int(crate))
                y = self._bot_rs_cable.process(x)
                self._bot_cable = np.concatenate([self._bot_cable, y])
            if self._phones_stream is not None:
                prate = self.devices["headphones"]["rate"]
                if self._bot_rs_phones is None or getattr(self._bot_rs_phones, "src", None) != int(rate):
                    self._bot_rs_phones = _Resampler(int(rate), int(prate))
                z = self._bot_rs_phones.process(x)
                self._bot_phones = np.concatenate([self._bot_phones, z])
        return True

    def bot_pending_seconds(self) -> float:
        with self._lock:
            c = len(self._bot_cable) / self.devices.get("cable", {}).get("rate", 48000) if self._cable_stream is not None else 0
            p = len(self._bot_phones) / self.devices.get("headphones", {}).get("rate", 48000) if self._phones_stream is not None else 0
        return max(c, p)

    def bot_active(self) -> bool:
        return self.bot_pending_seconds() > 0.01

    def stop_bot(self) -> None:
        t0 = time.perf_counter()
        with self._lock:
            self._bot_cable = np.zeros(0, dtype=np.float32)
            self._bot_phones = np.zeros(0, dtype=np.float32)
            self._bot_gen += 1
        self.last_stop_latency_ms = round((time.perf_counter() - t0) * 1000, 2)

    # ---------------- output loops ----------------
    @staticmethod
    def _to_channels(x: np.ndarray, ch: int) -> bytes:
        x = np.clip(x, -1.0, 1.0).astype(np.float32)
        if ch > 1:
            x = np.repeat(x[:, None], ch, axis=1).reshape(-1)
        return x.tobytes()

    def _cable_loop(self) -> None:
        s = self._cable_stream
        rate = self.devices["cable"]["rate"]
        ch = self.devices["cable"]["channels"]
        n = max(64, int(rate * BLOCK_SEC))
        while not self._stop.is_set():
            with self._lock:
                mic = self._mic_buf[:n]
                self._mic_buf = self._mic_buf[len(mic):]
                bot = self._bot_cable[:n]
                self._bot_cable = self._bot_cable[len(bot):]
            if len(mic) < n:
                mic = np.concatenate([mic, np.zeros(n - len(mic), dtype=np.float32)])
            if len(bot):
                if len(bot) < n:
                    bot = np.concatenate([bot, np.zeros(n - len(bot), dtype=np.float32)])
                mixed = mic + bot  # clipped in _to_channels
                self.bot_blocks_written += 1
            else:
                mixed = mic
            self.mic_blocks_written += 1
            try:
                s.write(self._to_channels(mixed, ch))
            except Exception as e:
                self.errors.append(f"cable write: {e}")
                time.sleep(0.05)

    def _phones_loop(self) -> None:
        s = self._phones_stream
        rate = self.devices["headphones"]["rate"]
        ch = self.devices["headphones"]["channels"]
        n = max(64, int(rate * BLOCK_SEC))
        while not self._stop.is_set():
            with self._lock:
                bot = self._bot_phones[:n]
                self._bot_phones = self._bot_phones[len(bot):]
            if len(bot) < n:
                bot = np.concatenate([bot, np.zeros(n - len(bot), dtype=np.float32)])
            try:
                s.write(self._to_channels(bot, ch))  # bot only, never mic
            except Exception as e:
                self.errors.append(f"phones write: {e}")
                time.sleep(0.05)

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "devices": dict(self.devices),
            "errors": list(self.errors[-5:]),
            "bot_pending_sec": round(self.bot_pending_seconds(), 2) if self._running else 0,
            "mic_source": "fallback" if self._fallback_stream is not None else ("ears" if time.monotonic() - self._last_feed_ts < 1.0 else "none"),
            "last_stop_latency_ms": self.last_stop_latency_ms,
        }
