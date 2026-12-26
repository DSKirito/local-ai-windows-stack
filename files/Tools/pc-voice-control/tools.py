from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import datetime as dt
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import mss
import psutil
from PIL import Image, ImageDraw, ImageFont
from send2trash import send2trash

from config import ConfigManager

log = logging.getLogger("pcvc.tools")

def enable_dpi_awareness() -> str:
    """Per-monitor DPI awareness so mss screenshots and SetCursorPos use the same physical pixels."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ok = ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        if ok:
            return "per_monitor_v2"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per_monitor"
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "unchanged"


DPI_AWARENESS = enable_dpi_awareness()

# Last screenshot coordinate space, used to scale click_screen from image pixels to the monitor.
_LAST_SCREENSHOT_META: dict[str, int] | None = None

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Win32 constants
SW_RESTORE = 9
SW_MAXIMIZE = 3
SW_MINIMIZE = 6
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_EXTENDEDKEY = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", wintypes.DWORD), ("_u", _INPUT_UNION)]


VK_MAP: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "win": 0x5B, "lwin": 0x5B, "super": 0x5B, "cmd": 0x5B,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "tab": 0x09, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "prtsc": 0x2C, "capslock": 0x14,
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE, "slash": 0xBF,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

EXTENDED_VKS = {0x5B, 0x5C, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x2C}

CRITICAL_PROCESSES = {
    "system", "idle", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "explorer.exe",
    "fontdrvhost.exe", "audiodg.exe", "conhost.exe",
}

APP_ALIASES: dict[str, list[str]] = {
    "chrome": ["chrome", "google chrome", "хром", "гугл хром"],
    "edge": ["edge", "microsoft edge", "эдж"],
    "firefox": ["firefox", "фаерфокс", "лиса"],
    "browser": ["браузер", "browser"],
    "discord": ["discord", "дискорд", "дс"],
    "telegram": ["telegram", "телеграм", "телега", "тг"],
    "steam": ["steam", "стим"],
    "explorer": ["проводник", "explorer", "файлы", "мой компьютер"],
    "notepad": ["блокнот", "notepad"],
    "calc": ["калькулятор", "calc", "calculator"],
    "paint": ["paint", "пейнт", "пэйнт"],
    "settings": ["настройки", "параметры", "settings", "ms-settings:"],
    "taskmgr": ["диспетчер задач", "taskmgr", "task manager"],
    "terminal": ["терминал", "terminal", "wt", "windows terminal"],
    "cmd": ["cmd", "командная строка"],
    "powershell": ["powershell", "пауэршелл"],
    "vscode": ["vs code", "vscode", "visual studio code", "код"],
    "cursor": ["cursor", "курсор"],
    "spotify": ["spotify", "спотифай"],
    "obs": ["obs", "obs studio", "обс"],
    "vlc": ["vlc", "влс"],
    "word": ["word", "ворд", "winword"],
    "excel": ["excel", "эксель"],
    "open webui": ["open webui", "вебуи", "нейросеть", "чат"],
}

RISKY_TOOLS = {"close_app_or_process", "power_action", "delete_file", "run_powershell"}


def _send_vk(vk: int, key_up: bool = False) -> None:
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0))
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _press_combo(vks: list[int]) -> None:
    for vk in vks:
        _send_vk(vk, False)
        time.sleep(0.015)
    time.sleep(0.03)
    for vk in reversed(vks):
        _send_vk(vk, True)
        time.sleep(0.015)


def _clipboard_get_text() -> str:
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.GetClipboardData.restype = wintypes.HGLOBAL
    if not user32.OpenClipboard(None):
        return ""
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _clipboard_set_text(text: str) -> bool:
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    data = (text + "\0").encode("utf-16-le")
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
        return True
    finally:
        user32.CloseClipboard()


def _with_pycaw_volume(fn: Callable[[Any], Any]) -> Any:
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        devices = AudioUtilities.GetSpeakers()
        # pycaw >= 2025 exposes EndpointVolume directly on AudioDevice; fallback to Activate
        ep = getattr(devices, "EndpointVolume", None)
        if ep is None:
            from ctypes import cast, POINTER
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import IAudioEndpointVolume
            iface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            ep = cast(iface, POINTER(IAudioEndpointVolume))
        return fn(ep)
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass


@dataclass
class PendingAction:
    id: str
    tool_name: str
    arguments: dict[str, Any]
    description_ru: str
    created_at: float
    expires_at: float

    def to_dict(self) -> dict[str, Any]:
        rem = max(0.0, self.expires_at - time.time())
        return {
            "id": self.id,
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "description_ru": self.description_ru,
            "remaining_sec": round(rem, 1),
        }



def _ruler_font():
    for path in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf"):
        try:
            return ImageFont.truetype(path, 16)
        except Exception:
            continue
    return ImageFont.load_default()


def _draw_coordinate_rulers(img: Image.Image) -> None:
    """Thin tick marks and labels every 200 px along the top and left edges, in image coordinates."""
    draw = ImageDraw.Draw(img)
    font = _ruler_font()
    w, h = img.size
    color = (255, 230, 40)
    shadow = (0, 0, 0)
    for x in range(0, w, 200):
        draw.line([(x, 0), (x, 10)], fill=color, width=1)
        if x == 0:
            continue
        label = str(x)
        draw.text((x + 2, 1), label, fill=shadow, font=font)
        draw.text((x + 1, 0), label, fill=color, font=font)
    for y in range(0, h, 200):
        draw.line([(0, y), (10, y)], fill=color, width=1)
        if y == 0:
            continue
        label = str(y)
        draw.text((12, y + 1), label, fill=shadow, font=font)
        draw.text((11, y), label, fill=color, font=font)


def map_screenshot_xy(x: int, y: int, meta: Optional[dict[str, int]] = None) -> dict[str, Any]:
    """Map click coordinates from the last screenshot image space onto physical monitor pixels."""
    meta = meta if meta is not None else _LAST_SCREENSHOT_META
    x = int(x)
    y = int(y)
    if not meta:
        sw = int(user32.GetSystemMetrics(0))
        sh = int(user32.GetSystemMetrics(1))
        tx = max(0, min(sw - 1, x))
        ty = max(0, min(sh - 1, y))
        return {"screen_x": tx, "screen_y": ty, "mapping": "raw_no_screenshot"}

    img_w = int(meta["img_w"])
    img_h = int(meta["img_h"])
    screen_w = int(meta["screen_w"])
    screen_h = int(meta["screen_h"])
    left = int(meta.get("left", 0))
    top = int(meta.get("top", 0))

    if x > img_w or y > img_h:
        tx, ty = x, y
        mapping = "physical"
    else:
        tx = left + int(round(x * screen_w / img_w))
        ty = top + int(round(y * screen_h / img_h))
        mapping = "scaled_from_screenshot"

    tx = max(left, min(left + screen_w - 1, tx))
    ty = max(top, min(top + screen_h - 1, ty))
    return {"screen_x": tx, "screen_y": ty, "mapping": mapping}


class PCToolbox:
    def __init__(
        self,
        config: ConfigManager,
        on_timer_fire: Optional[Callable[[str], None]] = None,
        on_config_changed: Optional[Callable[[], None]] = None,
    ):
        self.config = config
        self.on_timer_fire = on_timer_fire
        self.on_config_changed = on_config_changed
        self._pending_lock = threading.RLock()
        self._pending: Optional[PendingAction] = None
        self._shortcut_cache: list[tuple[str, Path]] = []
        self._shortcut_cache_ts: float = 0.0
        self._timers: list[threading.Timer] = []
        self.stop_listening_requested = False

    # ---- Pending confirmation management ----

    def get_pending(self) -> Optional[PendingAction]:
        with self._pending_lock:
            if self._pending and time.time() > self._pending.expires_at:
                self._pending = None
            return self._pending

    def create_pending(self, tool_name: str, arguments: dict[str, Any]) -> PendingAction:
        desc = self._describe_risky_action(tool_name, arguments)
        ttl = float(self.config.get("confirm_ttl_sec", 25.0))
        now = time.time()
        pa = PendingAction(
            id=uuid.uuid4().hex[:8],
            tool_name=tool_name,
            arguments=arguments,
            description_ru=desc,
            created_at=now,
            expires_at=now + ttl,
        )
        with self._pending_lock:
            self._pending = pa
        return pa

    def cancel_pending(self) -> Optional[PendingAction]:
        with self._pending_lock:
            pa = self._pending
            self._pending = None
            return pa

    def confirm_pending(self) -> dict[str, Any]:
        with self._pending_lock:
            pa = self.get_pending()
            if not pa:
                return {"ok": False, "error": "Нет активного действия для подтверждения."}
            self._pending = None
        return self._execute_risky_now(pa.tool_name, pa.arguments)

    def _describe_risky_action(self, tool_name: str, args: dict[str, Any]) -> str:
        if tool_name == "close_app_or_process":
            return f"закрыть приложение или процесс «{args.get('name', '')}»"
        if tool_name == "power_action":
            act = str(args.get("action", "")).lower()
            delay = int(args.get("delay_seconds", 0) or 0)
            labels = {
                "shutdown": "выключить компьютер",
                "reboot": "перезагрузить компьютер",
                "sleep": "перевести компьютер в спящий режим",
                "cancel_shutdown": "отменить запланированное выключение компьютера",
            }
            base = labels.get(act, f"выполнить действие питания {act}")
            return f"{base} через {delay} сек" if delay > 0 else base
        if tool_name == "delete_file":
            return f"переместить в корзину файл «{args.get('path', '')}»"
        if tool_name == "run_powershell":
            expl = str(args.get("explanation", "")).strip()
            cmd = str(args.get("command", "")).strip()
            return f"выполнить команду PowerShell ({expl or cmd[:80]})"
        return f"выполнить действие {tool_name}"

    # ---- Dispatch ----

    def execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_name in RISKY_TOOLS:
            pa = self.create_pending(tool_name, arguments)
            prompt = f"Подтверди: {pa.description_ru}? Скажи «да» или «отмена»."
            return {
                "ok": True,
                "status": "confirmation_required",
                "pending_id": pa.id,
                "description_ru": pa.description_ru,
                "confirmation_prompt": prompt,
            }

        fn = getattr(self, f"tool_{tool_name}", None)
        if fn is None:
            return {"ok": False, "error": f"Неизвестный инструмент: {tool_name}"}
        try:
            return fn(**arguments)
        except TypeError as e:
            return {"ok": False, "error": f"Неверные аргументы для {tool_name}: {e}"}
        except Exception as e:
            log.exception("Tool %s failed", tool_name)
            return {"ok": False, "error": str(e)}

    def _execute_risky_now(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        fn = getattr(self, f"risky_{tool_name}", None)
        if fn is None:
            return {"ok": False, "error": f"Неизвестное опасное действие: {tool_name}"}
        try:
            return fn(**arguments)
        except Exception as e:
            log.exception("Risky tool %s failed", tool_name)
            return {"ok": False, "error": str(e)}

    # ---- Shortcut & Steam index ----

    def _get_shortcuts(self) -> list[tuple[str, Path]]:
        now = time.time()
        if self._shortcut_cache and (now - self._shortcut_cache_ts) < 300:
            return self._shortcut_cache
        roots = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
            Path.home() / "Desktop",
        ]
        found: list[tuple[str, Path]] = []
        for root in roots:
            if not root.exists():
                continue
            try:
                for p in root.rglob("*.lnk"):
                    found.append((p.stem.lower(), p))
            except Exception:
                pass
        self._shortcut_cache = found
        self._shortcut_cache_ts = now
        return found

    def _find_steam_game(self, query: str) -> Optional[tuple[str, str]]:
        q = query.lower().strip()
        steam_dirs = [
            Path(r"C:\Program Files (x86)\Steam\steamapps"),
            Path(r"D:\SteamLibrary\steamapps"),
            Path(r"E:\SteamLibrary\steamapps"),
        ]
        for sdir in steam_dirs:
            if not sdir.exists():
                continue
            for acf in sdir.glob("appmanifest_*.acf"):
                try:
                    txt = acf.read_text(encoding="utf-8", errors="ignore")
                    m_id = re.search(r'"appid"\s+"(\d+)"', txt)
                    m_name = re.search(r'"name"\s+"([^"]+)"', txt)
                    if m_id and m_name:
                        gname = m_name.group(1)
                        if q in gname.lower():
                            return (gname, m_id.group(1))
                except Exception:
                    pass
        return None

    # ---- Tier 1: Safe tools ----

    def tool_open_app(self, name: str) -> dict[str, Any]:
        raw = name.strip()
        q = raw.lower()

        # Resolve aliases
        canonical = q
        for key, aliases in APP_ALIASES.items():
            if q == key or q in aliases:
                canonical = key
                break

        direct_cmds: dict[str, Callable[[], None]] = {
            "browser": lambda: webbrowser.open("https://www.google.com"),
            "open webui": lambda: webbrowser.open("http://127.0.0.1:3000"),
            "explorer": lambda: subprocess.Popen(["explorer.exe"]),
            "notepad": lambda: subprocess.Popen(["notepad.exe"]),
            "calc": lambda: subprocess.Popen(["calc.exe"]),
            "paint": lambda: subprocess.Popen(["mspaint.exe"]),
            "settings": lambda: os.startfile("ms-settings:"),
            "taskmgr": lambda: subprocess.Popen(["taskmgr.exe"]),
            "terminal": lambda: subprocess.Popen(["wt.exe"]),
            "cmd": lambda: subprocess.Popen(["cmd.exe"]),
            "powershell": lambda: subprocess.Popen(["powershell.exe"]),
        }
        if canonical in direct_cmds:
            try:
                direct_cmds[canonical]()
                return {"ok": True, "opened": canonical}
            except Exception:
                pass

        # Search Start Menu & Desktop shortcuts
        search_terms = [canonical, q]
        shortcuts = self._get_shortcuts()
        for term in search_terms:
            # Exact match first
            for stem, path in shortcuts:
                if stem == term:
                    os.startfile(str(path))
                    return {"ok": True, "opened": path.stem, "path": str(path)}
            # Substring match
            for stem, path in shortcuts:
                if term in stem and "uninstall" not in stem and "удалить" not in stem:
                    os.startfile(str(path))
                    return {"ok": True, "opened": path.stem, "path": str(path)}

        # Check PATH executables
        for candidate in (canonical, f"{canonical}.exe", raw, f"{raw}.exe"):
            exe = shutil.which(candidate)
            if exe:
                subprocess.Popen([exe])
                return {"ok": True, "opened": candidate, "path": exe}

        # Check Steam games
        steam_hit = self._find_steam_game(raw)
        if steam_hit:
            gname, appid = steam_hit
            os.startfile(f"steam://rungameid/{appid}")
            return {"ok": True, "opened": gname, "steam_appid": appid}

        return {"ok": False, "error": f"Не удалось найти приложение «{raw}»."}

    def tool_open_url(self, url: str) -> dict[str, Any]:
        u = url.strip()
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
            u = "https://" + u
        webbrowser.open(u)
        return {"ok": True, "url": u}

    def tool_web_search(self, query: str, engine: str = "google") -> dict[str, Any]:
        q = urllib.parse.quote_plus(query.strip())
        eng = engine.lower().strip()
        urls = {
            "google": f"https://www.google.com/search?q={q}",
            "youtube": f"https://www.youtube.com/results?search_query={q}",
            "yandex": f"https://yandex.ru/search/?text={q}",
            "wikipedia": f"https://ru.wikipedia.org/w/index.php?search={q}",
        }
        url = urls.get(eng, urls["google"])
        webbrowser.open(url)
        return {"ok": True, "engine": eng, "url": url}

    def _enum_windows(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc_name = ""
            try:
                proc_name = psutil.Process(pid.value).name()
            except Exception:
                pass
            results.append({
                "hwnd": int(hwnd),
                "title": title,
                "process": proc_name,
                "pid": int(pid.value),
                "minimized": bool(user32.IsIconic(hwnd)),
                "maximized": bool(user32.IsZoomed(hwnd)),
            })
            return True

        user32.EnumWindows(EnumWindowsProc(cb), 0)
        return results

    def tool_list_windows(self) -> dict[str, Any]:
        wins = self._enum_windows()
        return {"ok": True, "count": len(wins), "windows": wins[:30]}

    def _find_window(self, title_query: str) -> Optional[dict[str, Any]]:
        q = title_query.lower().strip()
        wins = self._enum_windows()
        for w in wins:
            if q in w["title"].lower() or q in w["process"].lower():
                return w
        return None

    def _bring_to_front(self, hwnd: int) -> None:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        # Tap Alt briefly to bypass Windows foreground lock cleanly
        _send_vk(0x12, False)
        _send_vk(0x12, True)
        user32.SetForegroundWindow(hwnd)

    def tool_focus_window(self, title_query: str) -> dict[str, Any]:
        w = self._find_window(title_query)
        if not w:
            return {"ok": False, "error": f"Окно «{title_query}» не найдено."}
        self._bring_to_front(w["hwnd"])
        return {"ok": True, "focused": w["title"], "process": w["process"]}

    def tool_maximize_window(self, title_query: str) -> dict[str, Any]:
        w = self._find_window(title_query)
        if not w:
            return {"ok": False, "error": f"Окно «{title_query}» не найдено."}
        self._bring_to_front(w["hwnd"])
        user32.ShowWindow(w["hwnd"], SW_MAXIMIZE)
        return {"ok": True, "maximized": w["title"]}

    def tool_minimize_all(self) -> dict[str, Any]:
        _press_combo([VK_MAP["win"], VK_MAP["d"]])
        return {"ok": True, "action": "minimized_all"}

    def tool_set_volume(self, percent: Optional[int] = None, level: Optional[int] = None) -> dict[str, Any]:
        if percent is None:
            percent = level
        if percent is None:
            return {"ok": False, "error": "Не указан уровень громкости (percent или level)."}
        pct = max(0, min(100, int(percent)))
        try:
            def _do(ep: Any) -> int:
                ep.SetMasterVolumeLevelScalar(pct / 100.0, None)
                if pct > 0:
                    ep.SetMute(0, None)
                return round(ep.GetMasterVolumeLevelScalar() * 100)
            actual = _with_pycaw_volume(_do)
            return {"ok": True, "volume_percent": actual}
        except Exception as e:
            return {"ok": False, "error": f"Не удалось изменить громкость: {e}"}

    def tool_change_volume(self, delta: int) -> dict[str, Any]:
        d = int(delta)
        try:
            def _do(ep: Any) -> int:
                cur = round(ep.GetMasterVolumeLevelScalar() * 100)
                nxt = max(0, min(100, cur + d))
                ep.SetMasterVolumeLevelScalar(nxt / 100.0, None)
                if nxt > 0:
                    ep.SetMute(0, None)
                return round(ep.GetMasterVolumeLevelScalar() * 100)
            actual = _with_pycaw_volume(_do)
            return {"ok": True, "volume_percent": actual, "delta": d}
        except Exception:
            vk = VK_MAP["volume_up"] if d > 0 else VK_MAP["volume_down"]
            steps = max(1, abs(d) // 2)
            for _ in range(min(steps, 25)):
                _press_combo([vk])
            return {"ok": True, "delta": d, "fallback": "vk"}

    def tool_mute_volume(self, mute: Optional[bool] = None) -> dict[str, Any]:
        try:
            def _do(ep: Any) -> bool:
                if mute is None:
                    cur = bool(ep.GetMute())
                    ep.SetMute(0 if cur else 1, None)
                else:
                    ep.SetMute(1 if mute else 0, None)
                return bool(ep.GetMute())
            state = _with_pycaw_volume(_do)
            return {"ok": True, "muted": state}
        except Exception:
            _press_combo([VK_MAP["volume_mute"]])
            return {"ok": True, "toggled": True}

    def tool_media_control(self, action: str) -> dict[str, Any]:
        act = action.lower().strip()
        mapping = {
            "play_pause": VK_MAP["media_play_pause"],
            "play": VK_MAP["media_play_pause"],
            "pause": VK_MAP["media_play_pause"],
            "next": VK_MAP["media_next"],
            "prev": VK_MAP["media_prev"],
            "previous": VK_MAP["media_prev"],
            "stop": VK_MAP["media_stop"],
        }
        vk = mapping.get(act)
        if not vk:
            return {"ok": False, "error": f"Неизвестное медиа-действие: {action}"}
        _press_combo([vk])
        return {"ok": True, "action": act}

    def tool_press_hotkey(self, keys: str) -> dict[str, Any]:
        parts = [p.strip().lower() for p in keys.replace(" ", "").split("+") if p.strip()]
        vks: list[int] = []
        for p in parts:
            vk = VK_MAP.get(p)
            if vk is None:
                return {"ok": False, "error": f"Неизвестная клавиша: {p}"}
            vks.append(vk)
        if not vks:
            return {"ok": False, "error": "Пустое сочетание клавиш"}
        _press_combo(vks)
        return {"ok": True, "keys": "+".join(parts)}

    def tool_type_text(self, text: str, press_enter: bool = False) -> dict[str, Any]:
        prev = _clipboard_get_text()
        if not _clipboard_set_text(text):
            return {"ok": False, "error": "Не удалось записать текст в буфер обмена"}
        time.sleep(0.04)
        _press_combo([VK_MAP["ctrl"], VK_MAP["v"]])
        if press_enter:
            time.sleep(0.05)
            _press_combo([VK_MAP["enter"]])
        # Restore previous clipboard after paste settles
        if prev:
            def _restore() -> None:
                time.sleep(0.25)
                _clipboard_set_text(prev)
            threading.Thread(target=_restore, daemon=True).start()
        return {"ok": True, "typed_chars": len(text), "press_enter": bool(press_enter)}

    def tool_take_screenshot(self, save_to_desktop: bool = False) -> dict[str, Any]:
        global _LAST_SCREENSHOT_META
        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            mon_left = int(mon.get("left", 0))
            mon_top = int(mon.get("top", 0))
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.rgb)
        real_w, real_h = img.size
        saved_path = None
        if save_to_desktop:
            ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            out = Path.home() / "Desktop" / f"screenshot_{ts}.png"
            img.save(out, format="PNG")
            saved_path = str(out)

        # Crisp 1600px-wide image for vision (2560x1440 -> 1600x900).
        target_w = 1600
        if real_w > target_w:
            scale = target_w / real_w
            sw, sh = target_w, max(1, int(round(real_h * scale)))
            vis = img.resize((sw, sh), Image.Resampling.LANCZOS)
        else:
            sw, sh = real_w, real_h
            vis = img.copy()

        _draw_coordinate_rulers(vis)

        buf = io.BytesIO()
        vis.save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        _LAST_SCREENSHOT_META = {
            "img_w": sw,
            "img_h": sh,
            "screen_w": real_w,
            "screen_h": real_h,
            "left": mon_left,
            "top": mon_top,
        }
        res: dict[str, Any] = {
            "ok": True,
            "screen_width": real_w,
            "screen_height": real_h,
            "image_width": sw,
            "image_height": sh,
            "coordinate_space": f"{sw}x{sh}",
            "note": "Координаты на линейках сверху и слева — это пространство скриншота. Передавай их в click_screen как есть, масштабирование автоматическое.",
            "_vision_image_b64": b64,
        }
        if saved_path:
            res["saved_path"] = saved_path
        return res

    def tool_click_screen(self, x: int, y: int, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        mapped = map_screenshot_xy(int(x), int(y))
        tx = mapped["screen_x"]
        ty = mapped["screen_y"]
        user32.SetCursorPos(tx, ty)
        time.sleep(0.03)
        btn = button.lower().strip()
        if btn == "right":
            down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        elif btn == "middle":
            down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        else:
            down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        for _ in range(max(1, min(3, int(clicks)))):
            for fl in (down, up):
                inp = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=fl, time=0, dwExtraInfo=0))
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                time.sleep(0.02)
            time.sleep(0.05)
        return {
            "ok": True,
            "x": tx,
            "y": ty,
            "screenshot_xy": [int(x), int(y)],
            "screen_xy": [tx, ty],
            "mapping": mapped["mapping"],
            "button": btn,
            "clicks": int(clicks),
        }

    def tool_search_files(self, query: str, folder: str = "all") -> dict[str, Any]:
        q = query.lower().strip()
        home = Path.home()
        folder_map = {
            "desktop": [home / "Desktop"],
            "documents": [home / "Documents"],
            "downloads": [home / "Downloads"],
            "ai": [Path(r"C:\AI")],
            "all": [home / "Desktop", home / "Documents", home / "Downloads", Path(r"C:\AI")],
        }
        roots = folder_map.get(folder.lower().strip(), folder_map["all"])
        skip_dirs = {".git", "node_modules", ".venv", "__pycache__", ".cache", "venv"}
        matches: list[dict[str, Any]] = []
        max_depth = 4

        for root in roots:
            if not root.exists():
                continue
            root_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                depth = len(cur.parts) - root_depth
                dirnames[:] = [d for d in dirnames if d not in skip_dirs and depth < max_depth]
                for fn in filenames:
                    if q in fn.lower():
                        p = cur / fn
                        try:
                            st = p.stat()
                            matches.append({
                                "path": str(p),
                                "size_kb": round(st.st_size / 1024, 1),
                                "modified": dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                            })
                        except Exception:
                            matches.append({"path": str(p)})
                        if len(matches) >= 15:
                            return {"ok": True, "matches": matches, "truncated": True}
        return {"ok": True, "matches": matches, "truncated": False}

    def tool_open_file(self, path: str) -> dict[str, Any]:
        p = Path(path).expanduser()
        if not p.exists():
            return {"ok": False, "error": f"Путь не найден: {path}"}
        os.startfile(str(p))
        return {"ok": True, "opened": str(p)}

    def tool_system_stats(self) -> dict[str, Any]:
        cpu_pct = psutil.cpu_percent(interval=0.25)
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage("C:\\")
        gpu_info: dict[str, Any] = {}
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=5,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            ).strip()
            if out:
                parts = [x.strip() for x in out.splitlines()[0].split(",")]
                if len(parts) >= 5:
                    gpu_info = {
                        "name": parts[0],
                        "temp_c": int(parts[1]),
                        "util_percent": int(parts[2]),
                        "vram_used_mb": int(parts[3]),
                        "vram_total_mb": int(parts[4]),
                    }
        except Exception as e:
            gpu_info = {"error": str(e)}

        return {
            "ok": True,
            "cpu_percent": round(cpu_pct, 1),
            "ram_used_gb": round(vm.used / (1024 ** 3), 1),
            "ram_total_gb": round(vm.total / (1024 ** 3), 1),
            "ram_percent": round(vm.percent, 1),
            "disk_c_free_gb": round(disk.free / (1024 ** 3), 1),
            "disk_c_total_gb": round(disk.total / (1024 ** 3), 1),
            "gpu": gpu_info,
        }

    def tool_clipboard_read(self) -> dict[str, Any]:
        txt = _clipboard_get_text()
        return {"ok": True, "text": txt[:2000], "length": len(txt)}

    def tool_clipboard_write(self, text: str) -> dict[str, Any]:
        ok = _clipboard_set_text(text)
        return {"ok": ok, "length": len(text)}

    def tool_set_timer(self, seconds: int, label: str = "Таймер") -> dict[str, Any]:
        sec = max(1, min(86400, int(seconds)))
        lbl = str(label or "Таймер").strip()

        def _fire() -> None:
            if self.on_timer_fire:
                self.on_timer_fire(f"Таймер сработал: {lbl}")

        t = threading.Timer(sec, _fire)
        t.daemon = True
        t.start()
        self._timers.append(t)
        return {"ok": True, "seconds": sec, "label": lbl}

    def tool_rename_assistant(self, new_name: str) -> dict[str, Any]:
        clean = str(new_name).strip()
        if not clean or len(clean) > 40:
            return {"ok": False, "error": "Имя должно быть от 1 до 40 символов."}
        self.config.update({"assistant_name": clean})
        if self.on_config_changed:
            self.on_config_changed()
        return {"ok": True, "assistant_name": clean, "wake_words": self.config.get_effective_wake_words()}

    def tool_stop_listening(self) -> dict[str, Any]:
        self.stop_listening_requested = True
        return {
            "ok": True,
            "stop_listening": True,
            "message": "Микрофон будет выключен после того, как я закончу говорить.",
        }

    def consume_stop_listening(self) -> bool:
        flag = bool(self.stop_listening_requested)
        self.stop_listening_requested = False
        return flag

    def resolve_youtube(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "Пустой запрос YouTube."}
        m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", q)
        if m:
            vid = m.group(1)
            return {"ok": True, "video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": q}

        search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        }
        try:
            import httpx
            with httpx.Client(trust_env=True, timeout=12.0, follow_redirects=True, headers=headers) as client:
                resp = client.get(search_url)
                html = resp.text
        except Exception as e:
            return {"ok": False, "error": f"Не удалось получить поиск YouTube: {e}"}

        preferred = re.findall(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"', html)
        ids = re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        vid = preferred[0] if preferred else (ids[0] if ids else "")
        if not vid:
            return {"ok": False, "error": "Не нашёл видео по этому запросу на YouTube."}
        title = ""
        tm = re.search(
            r'"videoId":"' + re.escape(vid) + r'".{0,800}?"title":\{"runs":\[\{"text":"([^"]+)"',
            html,
        )
        if tm:
            title = tm.group(1)
        return {
            "ok": True,
            "video_id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title or q,
            "query": q,
        }

    def tool_play_youtube(self, query: str, open_browser: bool = True) -> dict[str, Any]:
        resolved = self.resolve_youtube(query)
        if not resolved.get("ok"):
            return resolved
        if open_browser:
            webbrowser.open(resolved["url"])
            resolved["opened"] = True
        else:
            resolved["opened"] = False
        return resolved

    # ---- Tier 2: Risky tools (executed ONLY after explicit confirmation) ----

    def risky_close_app_or_process(self, name: str) -> dict[str, Any]:
        q = name.lower().strip()
        q_exe = q if q.endswith(".exe") else f"{q}.exe"
        closed: list[str] = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info["name"] or "").lower()
                if not pname or pname in CRITICAL_PROCESSES:
                    continue
                if pname == q_exe or pname == q or (len(q) >= 3 and q in pname):
                    proc.terminate()
                    closed.append(f"{proc.info['name']} (PID {proc.info['pid']})")
            except Exception:
                pass
        if not closed:
            # Try matching by window title
            w = self._find_window(name)
            if w and w["process"].lower() not in CRITICAL_PROCESSES:
                try:
                    psutil.Process(w["pid"]).terminate()
                    closed.append(f"{w['process']} (PID {w['pid']})")
                except Exception:
                    pass
        if not closed:
            return {"ok": False, "error": f"Процесс «{name}» не найден или защищён."}
        return {"ok": True, "closed": closed}

    def risky_power_action(self, action: str, delay_seconds: int = 0) -> dict[str, Any]:
        act = action.lower().strip()
        delay = max(0, min(86400, int(delay_seconds or 0)))
        if act == "shutdown":
            subprocess.Popen(["shutdown", "/s", "/t", str(delay)], creationflags=0x08000000)
            return {"ok": True, "action": "shutdown", "delay_seconds": delay}
        if act == "reboot":
            subprocess.Popen(["shutdown", "/r", "/t", str(delay)], creationflags=0x08000000)
            return {"ok": True, "action": "reboot", "delay_seconds": delay}
        if act == "cancel_shutdown":
            subprocess.Popen(["shutdown", "/a"], creationflags=0x08000000)
            return {"ok": True, "action": "cancel_shutdown"}
        if act == "sleep":
            ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
            return {"ok": True, "action": "sleep"}
        return {"ok": False, "error": f"Неизвестное действие питания: {action}"}

    def risky_delete_file(self, path: str) -> dict[str, Any]:
        p = Path(path).expanduser()
        if not p.exists():
            return {"ok": False, "error": f"Файл или папка не найдены: {path}"}
        send2trash(str(p))
        return {"ok": True, "trashed": str(p)}

    def risky_run_powershell(self, command: str, explanation: str = "") -> dict[str, Any]:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=0x08000000,
        )
        return {
            "ok": res.returncode == 0,
            "exit_code": res.returncode,
            "stdout": (res.stdout or "")[:2000],
            "stderr": (res.stderr or "")[:1000],
            "explanation": explanation,
        }


# OpenAI-compatible tool definitions
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Открыть программу, игру Steam или системное приложение Windows (Chrome, Discord, Telegram, Steam, Explorer, Notepad, Calc, Settings, Terminal, VS Code, Cursor, Spotify и др.).",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Название программы или игры"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "Открыть указанный URL в браузере по умолчанию.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Ссылка, например youtube.com или https://..."}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Открыть поиск в браузере (Google, YouTube, Яндекс или Википедия).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Поисковый запрос"},
                    "engine": {"type": "string", "enum": ["google", "youtube", "yandex", "wikipedia"], "description": "Поисковая система (по умолчанию google)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_windows",
            "description": "Получить список открытых видимых окон на рабочем столе Windows.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_window",
            "description": "Переключиться на окно по части его заголовка или имени процесса.",
            "parameters": {
                "type": "object",
                "properties": {"title_query": {"type": "string", "description": "Часть названия окна или процесса"}},
                "required": ["title_query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "maximize_window",
            "description": "Развернуть окно на весь экран по части его названия.",
            "parameters": {
                "type": "object",
                "properties": {"title_query": {"type": "string"}},
                "required": ["title_query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "minimize_all",
            "description": "Свернуть все окна и показать рабочий стол (Win+D).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "Установить общую громкость Windows в процентах от 0 до 100.",
            "parameters": {
                "type": "object",
                "properties": {
                    "percent": {"type": "integer", "minimum": 0, "maximum": 100},
                    "level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Синоним percent. Для максимума передай 100."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "change_volume",
            "description": "Изменить громкость Windows на указанную дельту (например +15 для громче или -15 для тише).",
            "parameters": {
                "type": "object",
                "properties": {"delta": {"type": "integer", "description": "Изменение в процентах, например 15 или -20"}},
                "required": ["delta"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mute_volume",
            "description": "Выключить или включить звук Windows (если mute не указан — переключить).",
            "parameters": {
                "type": "object",
                "properties": {"mute": {"type": "boolean"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_control",
            "description": "Управление воспроизведением музыки/видео: пауза/воспроизведение, следующий или предыдущий трек, стоп.",
            "parameters": {
                "type": "object",
                "properties": {"action": {"type": "string", "enum": ["play_pause", "next", "prev", "stop"]}},
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_hotkey",
            "description": "Нажать сочетание клавиш, например ctrl+c, alt+tab, win+shift+s, f11, enter, escape.",
            "parameters": {
                "type": "object",
                "properties": {"keys": {"type": "string", "description": "Сочетание клавиш через +"}},
                "required": ["keys"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Напечатать текст (включая русский) в активное окно через буфер обмена и Ctrl+V.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Текст для ввода"},
                    "press_enter": {"type": "boolean", "description": "Нажать Enter после ввода"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "take_screenshot",
            "description": "Сделать скриншот экрана, чтобы увидеть, что сейчас открыто, прочитать ошибку или найти координаты элемента. Можно также сохранить PNG на Рабочий стол.",
            "parameters": {
                "type": "object",
                "properties": {"save_to_desktop": {"type": "boolean", "description": "Сохранить PNG на Рабочий стол"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_screen",
            "description": "Кликнуть мышью по координатам (x, y). Pass (x, y) in the screenshot's coordinate space (shown on the top/left ruler of take_screenshot); scaling to real monitor resolution is automatic.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "clicks": {"type": "integer", "minimum": 1, "maximum": 3},
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Найти файлы на Рабочем столе, в Документах, Загрузках или C:\AI.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Часть имени файла"},
                    "folder": {"type": "string", "enum": ["all", "desktop", "documents", "downloads", "ai"]},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_file",
            "description": "Открыть файл или папку по полному пути.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_stats",
            "description": "Получить текущую загрузку CPU, оперативной памяти, свободное место на диске C и температуру/загрузку/VRAM видеокарты NVIDIA.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clipboard_read",
            "description": "Прочитать текст из буфера обмена Windows.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clipboard_write",
            "description": "Записать текст в буфер обмена Windows.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer",
            "description": "Поставить фоновый таймер с голосовым напоминанием.",
            "parameters": {
                "type": "object",
                "properties": {
                    "seconds": {"type": "integer", "minimum": 1},
                    "label": {"type": "string", "description": "Название напоминания"},
                },
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_assistant",
            "description": "Изменить имя голосового ассистента (кодовое слово для активации).",
            "parameters": {
                "type": "object",
                "properties": {"new_name": {"type": "string", "description": "Новое имя ассистента"}},
                "required": ["new_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_listening",
            "description": "Выключить прослушивание микрофона после короткого прощания. Используй, когда пользователь говорит «стоп», «хватит», «отключись», «выключи микрофон», «усни».",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_youtube",
            "description": "Найти конкретное видео или песню на YouTube по названию и сразу открыть страницу просмотра watch?v=..., чтобы воспроизведение началось. Используй, когда пользователь просит включить названный трек или ролик. Не используй, если нужное уже открыто на экране — тогда сначала сделай скриншот и кликни.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Название песни, видео или исполнителя"}},
                "required": ["query"],
            },
        },
    },
    # Tier 2 (Risky — require confirmation)
    {
        "type": "function",
        "function": {
            "name": "close_app_or_process",
            "description": "ОПАСНОЕ ДЕЙСТВИЕ (требует подтверждения): закрыть приложение, игру или процесс.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Имя процесса или окна, например chrome, steam, cs2"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "power_action",
            "description": "ОПАСНОЕ ДЕЙСТВИЕ (требует подтверждения): выключить, перезагрузить, усыпить компьютер или отменить выключение.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["shutdown", "reboot", "sleep", "cancel_shutdown"]},
                    "delay_seconds": {"type": "integer", "minimum": 0, "description": "Задержка в секундах (0 = сразу)"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "ОПАСНОЕ ДЕЙСТВИЕ (требует подтверждения): переместить файл или папку в Корзину Windows.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Полный путь к файлу или папке"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_powershell",
            "description": "ОПАСНОЕ ДЕЙСТВИЕ (требует подтверждения): выполнить команду PowerShell для сложных системных задач, когда нет отдельного инструмента.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Команда PowerShell"},
                    "explanation": {"type": "string", "description": "Краткое понятное объяснение на русском, что сделает команда"},
                },
                "required": ["command", "explanation"],
            },
        },
    },
]
