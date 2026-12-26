"""
Windows Named Pipe client for the Leppsoft Soundpad Remote Control interface.

Pipe:      \\\\.\\pipe\\sp_remote_control   (exists while Soundpad is running)
Encoding:  UTF-8 in both directions (official Java sample decodes responses as UTF-8,
           the .NET connector reads/writes UTF-8).
Protocol:  one command per connection write, e.g.  DoPlaySound(3, true, true)
           Replies:
             R-200                      success
             R-4xx / R-5xx: message     error (e.g. R-404: Command not found.)
             XML                        GetSoundlist()
             PLAYING/STOPPED/...        GetPlayStatus()
             number                     GetSoundFileCount(), IsTrial()
Uses only ctypes (kernel32), so no pywin32 is needed.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

PIPE_PATH = r"\\.\pipe\sp_remote_control"

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_ACCESS_DENIED = 5
ERROR_PIPE_BUSY = 231
ERROR_MORE_DATA = 234
ERROR_BROKEN_PIPE = 109
ERROR_PIPE_NOT_CONNECTED = 233

SOUNDPAD_OFFLINE_HINT = (
    "Soundpad недоступен: не найден канал \\\\.\\pipe\\sp_remote_control. "
    "Запустите Soundpad и проверьте, что Remote Control включён, "
    "затем повторите."
)


class SoundpadError(Exception):
    """Base error."""


class SoundpadOffline(SoundpadError):
    """Pipe not found or connection lost."""


class SoundpadCommandError(SoundpadError):
    """Soundpad answered with R-4xx/R-5xx."""

    def __init__(self, command: str, response: str):
        super().__init__(f"{command} -> {response}")
        self.command = command
        self.response = response


@dataclass
class Sound:
    index: int
    title: str
    url: str
    duration: str
    artist: str = ""

    def as_dict(self) -> dict:
        return {"index": self.index, "title": self.title, "duration": self.duration, "url": self.url}


def _b(v: bool) -> str:
    # Java sample sends Boolean.toString -> "true"/"false"
    return "true" if v else "false"


def _quote(path: str) -> str:
    if '"' in path:
        raise SoundpadError("Путь к файлу содержит кавычку, Soundpad такой путь не примет.")
    return '"' + path + '"'


class WindowsPipeTransport:
    """Raw request/response over the Soundpad named pipe using kernel32."""

    def __init__(self, pipe_path: str = PIPE_PATH, timeout_ms: int = 3000):
        if sys.platform != "win32":
            raise SoundpadOffline("Named pipes Soundpad доступны только в Windows.")
        self.pipe_path = pipe_path
        self.timeout_ms = timeout_ms
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k = self.k32
        k.CreateFileW.restype = ctypes.c_void_p
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k.WriteFile.restype = ctypes.c_int
        k.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
                                ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        k.ReadFile.restype = ctypes.c_int
        k.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
                               ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        k.PeekNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                    ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]

    def _open(self):
        deadline = time.monotonic() + self.timeout_ms / 1000
        while True:
            h = self.k32.CreateFileW(self.pipe_path, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
            if h is not None and h != INVALID_HANDLE_VALUE:
                return h
            err = ctypes.get_last_error()
            if err == ERROR_PIPE_BUSY and time.monotonic() < deadline:
                self.k32.WaitNamedPipeW(self.pipe_path, 500)
                continue
            if err == ERROR_ACCESS_DENIED:
                raise SoundpadOffline(
                    "Нет доступа к каналу Soundpad (запустите модуль от того же пользователя, что и Soundpad).")
            raise SoundpadOffline(SOUNDPAD_OFFLINE_HINT)

    def request(self, command: str) -> str:
        h = self._open()
        try:
            # The pipe is a message-type pipe, but a handle reads in byte mode by default:
            # a reply bigger than the buffer (a long sound list) would then be cut silently.
            # Message read mode makes ReadFile report ERROR_MORE_DATA until the whole reply is read.
            mode = ctypes.c_uint32(0x00000002)  # PIPE_READMODE_MESSAGE
            self.k32.SetNamedPipeHandleState(h, ctypes.byref(mode), None, None)
            data = command.encode("utf-8")
            written = ctypes.c_uint32(0)
            if not self.k32.WriteFile(h, data, len(data), ctypes.byref(written), None):
                raise SoundpadOffline(
                    f"Не удалось отправить команду в Soundpad (ошибка {ctypes.get_last_error()}).")
            chunks: list[bytes] = []
            buf = ctypes.create_string_buffer(65536)
            got_any = False
            idle_deadline = time.monotonic() + self.timeout_ms / 1000
            while True:
                read = ctypes.c_uint32(0)
                ok = self.k32.ReadFile(h, buf, len(buf), ctypes.byref(read), None)
                err = 0 if ok else ctypes.get_last_error()
                if read.value:
                    chunks.append(buf.raw[: read.value])
                    got_any = True
                if ok:
                    break  # full message (message-mode) or currently available bytes (byte-mode)
                if err == ERROR_MORE_DATA:
                    continue  # message larger than the buffer, keep reading
                if err in (ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED):
                    break
                raise SoundpadOffline(f"Ошибка чтения ответа Soundpad (ошибка {err}).")
            if not got_any:
                # Byte-mode pipe: the reply may not be there yet right after the write.
                while time.monotonic() < idle_deadline:
                    avail = ctypes.c_uint32(0)
                    if not self.k32.PeekNamedPipe(h, None, 0, None, ctypes.byref(avail), None):
                        break
                    if avail.value:
                        read = ctypes.c_uint32(0)
                        self.k32.ReadFile(h, buf, len(buf), ctypes.byref(read), None)
                        if read.value:
                            chunks.append(buf.raw[: read.value])
                        break
                    time.sleep(0.01)
            return b"".join(chunks).decode("utf-8", "replace").rstrip("\x00").strip()
        finally:
            self.k32.CloseHandle(h)


class SoundpadClient:
    """High level Soundpad commands. transport only needs request(str) -> str."""

    def __init__(self, transport=None, min_interval: float = 0.005):
        self._transport = transport
        self.lock = threading.RLock()
        self.min_interval = min_interval
        self._last = 0.0

    @property
    def transport(self):
        if self._transport is None:
            self._transport = WindowsPipeTransport()
        return self._transport

    def send(self, command: str) -> str:
        with self.lock:
            # Official samples wait 1 ms between calls: too many requests at once can break the pipe.
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                return (self.transport.request(command) or "").strip()
            finally:
                self._last = time.monotonic()

    def _do(self, command: str) -> str:
        resp = self.send(command)
        if not resp:
            raise SoundpadOffline(SOUNDPAD_OFFLINE_HINT)
        if not resp.startswith("R-200"):
            raise SoundpadCommandError(command, resp)
        return resp

    def is_alive(self) -> bool:
        try:
            return self.send("IsAlive()").startswith("R-200")
        except SoundpadOffline:
            return False

    def play_status(self) -> str:
        resp = self.send("GetPlayStatus()")
        if not resp:
            raise SoundpadOffline(SOUNDPAD_OFFLINE_HINT)
        return resp.upper()

    def is_trial(self) -> bool | None:
        resp = self.send("IsTrial()")
        if resp in ("0", "1"):
            return resp == "1"
        if resp.lower() in ("true", "false"):
            return resp.lower() == "true"
        return None

    def sound_count(self) -> int | None:
        resp = self.send("GetSoundFileCount()")
        try:
            return int(resp)
        except ValueError:
            return None

    def soundlist(self) -> list[Sound]:
        resp = self.send("GetSoundlist()")
        if not resp:
            raise SoundpadOffline(SOUNDPAD_OFFLINE_HINT)
        if resp.startswith("R-"):
            raise SoundpadCommandError("GetSoundlist()", resp)
        return parse_soundlist(resp)

    def play(self, index: int, speakers: bool = True, mic: bool = True) -> str:
        return self._do(f"DoPlaySound({int(index)}, {_b(speakers)}, {_b(mic)})")

    def stop(self) -> str:
        return self._do("DoStopSound()")

    def add_sound(self, path: str) -> str:
        return self._do(f"DoAddSound({_quote(path)})")

    def select_row(self, row: int) -> str:
        return self._do(f"DoSelectIndex({int(row)})")

    def remove_selected(self, from_disk: bool = False) -> str:
        # from_disk=True would open a confirmation dialog in Soundpad, never use it.
        return self._do(f"DoRemoveSelectedEntries({_b(from_disk)})")

    def search(self, term: str) -> str:
        return self._do(f"DoSearch({_quote(term)})")

    def reset_search(self) -> str:
        return self._do("DoResetSearch()")

    def undo(self) -> str:
        return self._do("DoUndo()")


def parse_soundlist(xml_text: str) -> list[Sound]:
    xml_text = xml_text.lstrip("\ufeff").strip()
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise SoundpadError(f"Не удалось разобрать список звуков Soundpad: {e}")
    out: list[Sound] = []
    for el in root.iter("Sound"):
        a = el.attrib
        try:
            idx = int(a.get("index", "0"))
        except ValueError:
            idx = 0
        url = a.get("url", "")
        title = a.get("title") or ""
        if not title and url:
            title = url.replace("\\", "/").rsplit("/", 1)[-1]
        out.append(Sound(index=idx, title=title, url=url, duration=a.get("duration", ""), artist=a.get("artist", "")))
    return out
