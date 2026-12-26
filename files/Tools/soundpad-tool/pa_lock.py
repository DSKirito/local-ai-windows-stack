"""Process-wide lock serializing PortAudio init/terminate and stream open/close.

pyaudiowpatch/PortAudio on Windows is not safe when PyAudio() instances are created or
terminated, or streams opened/closed, concurrently from different threads. Every such call
in server.py, ears.py and audio_mixer.py goes through this re-entrant lock.
Blocking read()/write() calls are NOT held under the lock.
"""
import threading

PA_LOCK = threading.RLock()
