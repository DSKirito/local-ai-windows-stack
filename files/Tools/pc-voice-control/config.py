from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "assistant_name": "Джарвис",
    "wake_words": ["джарвис", "компьютер"],
    "hotkey": "ctrl+alt+space",
    "voice": "eugene",
    "tts_enabled": True,
    "chime_enabled": True,
    "listen_on_start": True,
    "mic_device": "",
    "llm_url": "http://127.0.0.1:8085/v1",
    "llm_model": "Qwen4-35B-A3B-Uncensored-NVFP4",
    "llm_api_key": "",
    "reasoning_effort": "high",
    "max_tool_steps": 8,
    "active_window_sec": 7.0,
    "confirm_ttl_sec": 25.0,
    "vad_silence_sec": 0.75,
    "vad_min_speech_sec": 0.25,
    "vad_threshold_mult": 2.6,
}

AVAILABLE_VOICES = ["eugene", "aidar", "xenia", "baya", "kseniya"]

_RU_ENDINGS = (
    "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими",
    "ом", "ем", "ой", "ей", "ов", "ев", "ам", "ям", "ах", "ях",
    "а", "я", "у", "ю", "е", "и", "ы", "о", "ь",
)


def _normalize_word(w: str) -> str:
    return re.sub(r"[^\wа-яё]+", "", w.lower().replace("ё", "е"))


def _stem_word(w: str) -> str:
    w = _normalize_word(w)
    if len(w) <= 3:
        return w
    for end in _RU_ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 4:
            return w[: -len(end)]
    return w


class ConfigManager:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = dict(DEFAULT_CONFIG)
        self.load()

    def load(self) -> None:
        with self._lock:
            self._data = dict(DEFAULT_CONFIG)
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        for k, v in raw.items():
                            if k in DEFAULT_CONFIG:
                                self._data[k] = v
                except Exception:
                    pass
            self._ensure_name_in_wake_words()
            self.save()

    def _ensure_name_in_wake_words(self) -> None:
        name = str(self._data.get("assistant_name", "Джарвис")).strip()
        if not name:
            name = "Джарвис"
            self._data["assistant_name"] = name
        ww = self._data.get("wake_words") or []
        if isinstance(ww, str):
            ww = [x.strip() for x in re.split(r"[,;\n]+", ww) if x.strip()]
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in [name.lower(), *[str(x).strip().lower() for x in ww]]:
            if item and item not in seen:
                cleaned.append(item)
                seen.add(item)
        self._data["wake_words"] = cleaned

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def snapshot(self, mask_key: bool = False) -> dict[str, Any]:
        with self._lock:
            out = dict(self._data)
            out["wake_words"] = list(self._data.get("wake_words", []))
            if mask_key:
                k = str(out.get("llm_api_key", "") or "")
                if len(k) > 8:
                    out["llm_api_key_masked"] = f"{k[:4]}...{k[-4:]}"
                elif k:
                    out["llm_api_key_masked"] = "****"
                else:
                    out["llm_api_key_masked"] = ""
                out["has_api_key"] = bool(k)
                out.pop("llm_api_key", None)
            return out

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            old_name = str(self._data.get("assistant_name", "")).strip().lower()
            for k, v in patch.items():
                if k not in DEFAULT_CONFIG:
                    continue
                if k == "llm_api_key" and v == "__KEEP__":
                    continue
                if k == "wake_words":
                    if isinstance(v, str):
                        v = [x.strip().lower() for x in re.split(r"[,;\n]+", v) if x.strip()]
                    elif isinstance(v, list):
                        v = [str(x).strip().lower() for x in v if str(x).strip()]
                if k == "assistant_name":
                    v = str(v).strip()
                    if not v:
                        continue
                    # Replace old assistant name in wake_words if user did not pass wake_words explicitly
                    if "wake_words" not in patch:
                        ww = [w for w in self._data.get("wake_words", []) if w != old_name]
                        self._data["wake_words"] = [v.lower(), *ww]
                if k == "voice" and v not in AVAILABLE_VOICES:
                    continue
                if k in ("tts_enabled", "chime_enabled", "listen_on_start"):
                    v = bool(v)
                if k in ("max_tool_steps",):
                    v = max(1, min(12, int(v)))
                if k in ("active_window_sec", "confirm_ttl_sec", "vad_silence_sec", "vad_min_speech_sec", "vad_threshold_mult"):
                    v = float(v)
                self._data[k] = v
            self._ensure_name_in_wake_words()
            self.save()
            return self.snapshot(mask_key=True)

    def get_effective_wake_words(self) -> list[str]:
        with self._lock:
            name = str(self._data.get("assistant_name", "Джарвис")).strip().lower()
            ww = list(self._data.get("wake_words", []))
            res: list[str] = []
            for item in [name, *ww]:
                n = item.strip().lower()
                if n and n not in res:
                    res.append(n)
            return res

    def match_wake_word(self, text: str) -> tuple[bool, str]:
        """Return (matched, remaining_command_text)."""
        raw = text.strip()
        if not raw:
            return False, ""
        wake_words = self.get_effective_wake_words()
        # Multi-word wake phrase check first
        low_norm = raw.lower().replace("ё", "е")
        for ww in wake_words:
            ww_norm = ww.lower().replace("ё", "е")
            if " " in ww_norm:
                idx = low_norm.find(ww_norm)
                if idx != -1 and idx < 20:
                    rest = raw[idx + len(ww_norm):].lstrip(" ,.:;!?—-")
                    return True, rest

        # Single-word token matching with stem/prefix support
        tokens = list(re.finditer(r"[\wа-яёА-ЯЁ]+", raw))
        if not tokens:
            return False, ""
        wake_stems = [(_normalize_word(w), _stem_word(w)) for w in wake_words if " " not in w]

        # Check first 3 tokens (handles "эй, Джарвис, открой..." or "привет Джарвис...")
        for tok in tokens[:3]:
            t_norm = _normalize_word(tok.group(0))
            if not t_norm:
                continue
            t_stem = _stem_word(t_norm)
            for w_norm, w_stem in wake_stems:
                if not w_norm:
                    continue
                matched = False
                if t_norm == w_norm or t_stem == w_stem:
                    matched = True
                elif len(w_stem) >= 4 and (t_norm.startswith(w_stem) or w_norm.startswith(t_stem) and len(t_stem) >= 4):
                    matched = True
                if matched:
                    rest = raw[tok.end():].lstrip(" ,.:;!?—-")
                    return True, rest
        return False, ""

    def build_whisper_prompt(self) -> str:
        name = self.get("assistant_name", "Джарвис")
        ww = ", ".join(self.get_effective_wake_words())
        return (
            f"Голосовое управление Windows ПК. Ассистент {name}. Кодовые слова: {ww}. "
            "Команды: открой браузер, Chrome, Discord, Telegram, Steam, YouTube, "
            "поставь на паузу, следующий трек, громкость, потише, погромче, выключи звук, "
            "сделай скриншот, что на экране, проверь температуру видеокарты, сверни окна, "
            "найди файл, закрой, перезагрузи, выключи компьютер, таймер, да, отмена."
        )
