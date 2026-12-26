from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import numpy as np
import sounddevice as sd
import torch

from audio_lock import PA_LOCK, TTS_SPEAKING, mark_tts_end
from config import AVAILABLE_VOICES, BASE_DIR

log = logging.getLogger("pcvc.tts")

MODEL_PATH = BASE_DIR / "models" / "v5_ru.pt"
SAMPLE_RATE = 48000


# ---------------------------------------------------------------------------
# Russian number-to-words (self-contained, no external packages)
# ---------------------------------------------------------------------------

_ONES_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_ONES_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_TEENS = [
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
    "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]

# Genitive forms
_ONES_GEN = ["", "одного", "двух", "трёх", "четырёх", "пяти", "шести", "семи", "восьми", "девяти"]
_ONES_GEN_F = ["", "одной", "двух", "трёх", "четырёх", "пяти", "шести", "семи", "восьми", "девяти"]
_TEENS_GEN = [
    "десяти", "одиннадцати", "двенадцати", "тринадцати", "четырнадцати",
    "пятнадцати", "шестнадцати", "семнадцати", "восемнадцати", "девятнадцати",
]
_TENS_GEN = ["", "", "двадцати", "тридцати", "сорока", "пятидесяти", "шестидесяти", "семидесяти", "восьмидесяти", "девяноста"]
_HUNDREDS_GEN = ["", "ста", "двухсот", "трёхсот", "четырёхсот", "пятисот", "шестисот", "семисот", "восьмисот", "девятисот"]

# (singular, genitive singular / few, genitive plural, feminine?)
_SCALES = [
    None,
    ("тысяча", "тысячи", "тысяч", True),
    ("миллион", "миллиона", "миллионов", False),
    ("миллиард", "миллиарда", "миллиардов", False),
    ("триллион", "триллиона", "триллионов", False),
]


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n)) % 100
    if 11 <= n <= 14:
        return many
    d = n % 10
    if d == 1:
        return one
    if 2 <= d <= 4:
        return few
    return many


def _triplet_nom(n: int, feminine: bool) -> list[str]:
    out: list[str] = []
    h, rest = divmod(n, 100)
    if h:
        out.append(_HUNDREDS[h])
    if 10 <= rest <= 19:
        out.append(_TEENS[rest - 10])
    else:
        t, o = divmod(rest, 10)
        if t:
            out.append(_TENS[t])
        if o:
            out.append((_ONES_F if feminine else _ONES_M)[o])
    return out


def _triplet_gen(n: int, feminine: bool) -> list[str]:
    out: list[str] = []
    h, rest = divmod(n, 100)
    if h:
        out.append(_HUNDREDS_GEN[h])
    if 10 <= rest <= 19:
        out.append(_TEENS_GEN[rest - 10])
    else:
        t, o = divmod(rest, 10)
        if t:
            out.append(_TENS_GEN[t])
        if o:
            out.append((_ONES_GEN_F if feminine else _ONES_GEN)[o])
    return out


def _split_groups(n: int) -> list[int]:
    groups = []
    while n > 0:
        n, g = divmod(n, 1000)
        groups.append(g)
    return groups or [0]


def int_to_words(n: int, feminine: bool = False) -> str:
    n = int(n)
    if n == 0:
        return "ноль"
    neg = n < 0
    n = abs(n)
    groups = _split_groups(n)
    if len(groups) > len(_SCALES):
        # Extremely large: read digit by digit
        words = " ".join(_ONES_M[int(d)] if d != "0" else "ноль" for d in str(n))
        return ("минус " + words) if neg else words
    parts: list[str] = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        if idx == 0:
            parts.extend(_triplet_nom(g, feminine))
        else:
            one, few, many, fem = _SCALES[idx]
            parts.extend(_triplet_nom(g, fem))
            parts.append(plural_ru(g, one, few, many))
    text = " ".join(parts)
    return ("минус " + text) if neg else text


def int_to_words_gen(n: int, feminine: bool = False) -> str:
    """Genitive case: 61 -> «шестидесяти одного», 6 -> «шести»."""
    n = int(n)
    if n == 0:
        return "ноля"
    neg = n < 0
    n = abs(n)
    groups = _split_groups(n)
    if len(groups) > len(_SCALES):
        return int_to_words(-n if neg else n)
    parts: list[str] = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        if idx == 0:
            parts.extend(_triplet_gen(g, feminine))
        else:
            one, few, many, fem = _SCALES[idx]
            parts.extend(_triplet_gen(g, fem))
            # scale noun genitive: тысячи / тысяч, миллиона / миллионов
            parts.append(plural_ru(g, few, many, many) if idx == 1 else plural_ru(g, few, many, many))
    text = " ".join(parts)
    return ("минус " + text) if neg else text


def _frac_digits(frac: str) -> str:
    return frac


def number_to_words(num: str, feminine: bool = False) -> str:
    """Convert a numeric string like '-43,7' / '43.7' / '1 024' to Russian words."""
    s = num.strip().replace("\u00a0", " ").replace(" ", "")
    neg = s.startswith("-") or s.startswith("−")
    s = s.lstrip("-−+")
    if "," in s or "." in s:
        whole, frac = re.split(r"[.,]", s, maxsplit=1)
        whole = whole or "0"
        frac = frac or "0"
        w = int(whole)
        head = int_to_words(w, feminine)
        if neg and w == 0:
            head = "минус " + head
        elif neg:
            head = "минус " + head if not head.startswith("минус") else head
        if frac.startswith("0") and len(frac) > 1 or (len(frac) > 1 and set(frac) == {"0"}):
            tail = " ".join("ноль" if d == "0" else _ONES_M[int(d)] for d in frac)
        elif frac == "0":
            tail = "ноль"
        else:
            # Drop trailing zeros: 7,50 -> семь и пять? Keep value: 50 -> пятьдесят
            tail = int_to_words(int(frac))
        return f"{head} и {tail}"
    val = int(s or "0")
    return int_to_words(-val if neg else val, feminine)


def number_to_words_gen(num: str) -> str:
    s = num.strip().replace(" ", "")
    neg = s.startswith("-") or s.startswith("−")
    s = s.lstrip("-−+")
    if "," in s or "." in s:
        whole, frac = re.split(r"[.,]", s, maxsplit=1)
        whole = whole or "0"
        frac = frac or "0"
        head = int_to_words_gen(int(whole))
        if neg:
            head = "минус " + head
        if (frac.startswith("0") and len(frac) > 1) or frac == "0":
            tail = " ".join(
                ("ноля" if d == "0" else _ONES_GEN[int(d)]) for d in frac
            )
        else:
            tail = int_to_words_gen(int(frac))
        return f"{head} и {tail}"
    val = int(s or "0")
    return int_to_words_gen(-val if neg else val)


def _is_decimal(num: str) -> bool:
    return ("," in num) or ("." in num)


def _agree(num: str, one: str, few: str, many: str) -> str:
    if _is_decimal(num):
        return few  # «сорок три и семь гигабайта»
    s = num.strip().lstrip("-−+").replace(" ", "")
    try:
        return plural_ru(int(s), one, few, many)
    except ValueError:
        return many


# unit key -> (one, few, many)
_UNITS: list[tuple[str, tuple[str, str, str]]] = [
    (r"%|процент(?:а|ов)?", ("процент", "процента", "процентов")),
    (r"°\s*[CcСс]?|℃|градус(?:а|ов)?(?:\s+цельсия)?", ("градус", "градуса", "градусов")),
    (r"[Гг][Бб]|GB|Gb", ("гигабайт", "гигабайта", "гигабайт")),
    (r"[Мм][Бб]|MB|Mb", ("мегабайт", "мегабайта", "мегабайт")),
    (r"[Кк][Бб]|KB|Kb", ("килобайт", "килобайта", "килобайт")),
    (r"[Тт][Бб]|TB|Tb", ("терабайт", "терабайта", "терабайт")),
    (r"[Гг][Гг][Цц]|GHz", ("гигагерц", "гигагерца", "гигагерц")),
    (r"[Мм][Гг][Цц]|MHz", ("мегагерц", "мегагерца", "мегагерц")),
    (r"[Кк][Гг][Цц]|kHz", ("килогерц", "килогерца", "килогерц")),
    (r"[Вв]т|W", ("ватт", "ватта", "ватт")),
    (r"FPS|fps|кадр(?:а|ов)?\s+в\s+секунду", ("кадр в секунду", "кадра в секунду", "кадров в секунду")),
    (r"мс|ms", ("миллисекунда", "миллисекунды", "миллисекунд")),
    (r"сек(?:унд(?:а|ы)?)?|с", ("секунда", "секунды", "секунд")),
    (r"мин(?:ут(?:а|ы)?)?", ("минута", "минуты", "минут")),
    (r"час(?:а|ов)?|ч", ("час", "часа", "часов")),
]

_NUM = r"[-−]?\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?"


def _unit_regex() -> str:
    return "|".join(f"(?:{p})" for p, _ in _UNITS)


def _match_unit(token: str) -> tuple[str, str, str] | None:
    t = token.strip()
    for pat, forms in _UNITS:
        if re.fullmatch(pat, t):
            return forms
    return None


_LATIN_WORDS = {
    "cpu": "процессор",
    "gpu": "видеокарта",
    "ram": "память",
    "vram": "видеопамять",
    "ssd": "эс эс ди",
    "hdd": "эйч ди ди",
    "rtx": "эр тэ икс",
    "gtx": "джи тэ икс",
    "ti": "ти",
    "windows": "виндоус",
    "steam": "стим",
    "youtube": "ютуб",
    "discord": "дискорд",
    "chrome": "хром",
    "google": "гугл",
    "telegram": "телеграм",
    "spotify": "спотифай",
    "nvidia": "энвидиа",
    "geforce": "джифорс",
    "amd": "амд",
    "intel": "интел",
    "ryzen": "райзен",
    "usb": "ю эс би",
    "wifi": "вай фай",
    "bluetooth": "блютуз",
    "fps": "эф пи эс",
    "pc": "пи си",
    "ai": "эй ай",
    "ok": "окей",
    "webui": "веб ю ай",
    "edge": "эдж",
    "firefox": "фаерфокс",
    "cursor": "курсор",
    "python": "питон",
    "obs": "о би эс",
    "vlc": "ви эл си",
    "hz": "герц",
}

_LETTER_NAMES = {
    "a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф",
    "g": "джи", "h": "эйч", "i": "ай", "j": "джей", "k": "кей", "l": "эл",
    "m": "эм", "n": "эн", "o": "оу", "p": "пи", "q": "кью", "r": "ар",
    "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл ю", "x": "икс",
    "y": "уай", "z": "зет",
}

_TRANSLIT = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф",
    "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л",
    "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
    "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс",
    "y": "и", "z": "з",
}


def _latin_word(word: str) -> str:
    low = word.lower()
    if low in _LATIN_WORDS:
        return _LATIN_WORDS[low]
    if len(low) <= 3:
        return " ".join(_LETTER_NAMES.get(ch, ch) for ch in low)
    return "".join(_TRANSLIT.get(ch, ch) for ch in low)


def _spell_remaining_digits(s: str) -> str:
    def repl(m: re.Match) -> str:
        return " ".join("ноль" if d == "0" else _ONES_M[int(d)] for d in m.group(0))
    return re.sub(r"\d+", repl, s)


def normalize_for_tts(text: str) -> str:
    if not text:
        return ""
    s = text.strip()
    s = s.replace("\u00a0", " ").replace("−", "-").replace("–", "-")
    s = s.replace("℃", " °C ")

    # Markdown & URLs
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"`([^\`]+)`", r"\1", s)
    s = re.sub(r"https?://\S+", " ссылка ", s)
    s = re.sub(r"[*_#~>|]", " ", s)

    # Times HH:MM (before other number handling). Not if it's a ratio with spaces? times have no spaces.
    def time_repl(m: re.Match) -> str:
        hh = int(m.group(1))
        mm = m.group(2)
        h_words = int_to_words(hh)
        if mm.startswith("0"):
            m_words = "ноль " + int_to_words(int(mm))
        else:
            m_words = int_to_words(int(mm))
        return f" {h_words} {m_words} "
    s = re.sub(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)", time_repl, s)

    unit_alt = _unit_regex()

    # Slash pairs: 43.7 / 61.6 ГБ  -> nominative + «из» + genitive (+ unit agreeing with 2nd)
    def slash_repl(m: re.Match) -> str:
        a, b, unit = m.group(1), m.group(2), m.group(3)
        left = number_to_words(a)
        right = number_to_words_gen(b)
        out = f" {left} из {right}"
        if unit:
            forms = _match_unit(unit)
            if forms:
                out += " " + forms[2]
        return out + " "
    s = re.sub(
        rf"({_NUM})\s*/\s*({_NUM})(?:\s*({unit_alt})(?![A-Za-zА-Яа-яЁё]))?",
        slash_repl,
        s,
    )

    # «из 61» -> genitive «из шестидесяти одного»
    def iz_repl(m: re.Match) -> str:
        num, unit = m.group(1), m.group(2)
        out = " из " + number_to_words_gen(num)
        if unit:
            forms = _match_unit(unit)
            if forms:
                snum = num.strip().lstrip("-−+")
                if _is_decimal(num):
                    out += " " + forms[1]
                else:
                    n = abs(int(snum.replace(" ", "") or "0"))
                    out += " " + (forms[1] if n % 10 == 1 and n % 100 != 11 else forms[2])
        return out + " "
    s = re.sub(
        rf"\bиз\s+({_NUM})(?:\s*({unit_alt})(?![A-Za-zА-Яа-яЁё]))?",
        iz_repl,
        s,
        flags=re.IGNORECASE,
    )

    # Number + unit
    def unit_repl(m: re.Match) -> str:
        num, unit = m.group(1), m.group(2)
        forms = _match_unit(unit)
        feminine = bool(forms and forms[0] in ("секунда", "минута", "миллисекунда"))
        words = number_to_words(num, feminine=feminine)
        if not forms:
            return f" {words} {unit} "
        return f" {words} {_agree(num, *forms)} "
    s = re.sub(
        rf"({_NUM})\s*({unit_alt})(?![A-Za-zА-Яа-яЁё])",
        unit_repl,
        s,
    )

    # Remaining standalone numbers (including negatives)
    fem_follow = re.compile(r"^\s*(секунд|минут|миллисекунд|тысяч)", re.IGNORECASE)

    def num_repl(m: re.Match) -> str:
        feminine = bool(fem_follow.match(s[m.end():]))
        return " " + number_to_words(m.group(0), feminine=feminine) + " "
    s = re.sub(rf"(?<![\w]){_NUM}", num_repl, s)

    # Latin words / abbreviations
    s = re.sub(r"[A-Za-z]+", lambda m: _latin_word(m.group(0)), s)

    # Symbols
    s = s.replace("%", " процентов ").replace("°", " градусов ")
    s = s.replace("&", " и ").replace("+", " плюс ").replace("=", " равно ")
    s = s.replace("/", " ").replace("\\", " ")

    # Any leftover digits spelled digit-by-digit, then guarantee no ASCII digits
    if re.search(r"\d", s):
        s = _spell_remaining_digits(s)
    s = re.sub(r"\d", "", s)

    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_for_tts(text: str) -> str:
    return normalize_for_tts(text)


def _split_chunks(text: str, max_len: int = 380) -> list[str]:
    if len(text) <= max_len:
        return [text]
    parts = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    cur = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if len(cur) + len(p) + 1 <= max_len:
            cur = f"{cur} {p}".strip()
        else:
            if cur:
                chunks.append(cur)
            if len(p) > max_len:
                for i in range(0, len(p), max_len):
                    chunks.append(p[i : i + max_len])
                cur = ""
            else:
                cur = p
    if cur:
        chunks.append(cur)
    return chunks


class VoiceFeedback:
    def __init__(self, model_path: Path = MODEL_PATH):
        self.model_path = model_path
        self._model = None
        self._model_lock = threading.Lock()
        self._play_lock = threading.Lock()
        self._stop_event = threading.Event()
        self.loaded = False

    def load(self) -> bool:
        with self._model_lock:
            if self._model is not None:
                return True
            if not self.model_path.exists():
                log.error("Silero model not found at %s", self.model_path)
                return False
            try:
                torch.set_num_threads(4)
                imp = torch.package.PackageImporter(str(self.model_path))
                self._model = imp.load_pickle("tts_models", "model")
                self._model.to(torch.device("cpu"))
                self.loaded = True
                log.info("Silero v5 RU loaded from %s", self.model_path)
                return True
            except Exception as e:
                log.exception("Failed to load Silero model: %s", e)
                return False

    def stop(self) -> None:
        self._stop_event.set()

    def _play_pcm(self, audio: np.ndarray, sr: int = SAMPLE_RATE) -> None:
        if audio.size == 0:
            return
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        block = int(sr * 0.04)
        TTS_SPEAKING.set()
        try:
            with PA_LOCK:
                stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32", blocksize=block)
                stream.start()
            try:
                idx = 0
                n = len(audio)
                while idx < n and not self._stop_event.is_set():
                    chunk = audio[idx : idx + block]
                    if len(chunk) < block:
                        chunk = np.pad(chunk, (0, block - len(chunk)))
                    stream.write(chunk.reshape(-1, 1))
                    idx += block
            finally:
                with PA_LOCK:
                    try:
                        stream.stop()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass
        except Exception as e:
            log.warning("Audio output error: %s", e)
        finally:
            TTS_SPEAKING.clear()
            mark_tts_end()

    def play_chime(self, kind: str = "wake") -> None:
        with self._play_lock:
            self._stop_event.clear()
            sr = SAMPLE_RATE
            if kind == "wake":
                notes = [(587.33, 0.07), (880.0, 0.10)]
            elif kind == "confirm":
                notes = [(523.25, 0.08), (659.25, 0.08), (523.25, 0.10)]
            elif kind == "cancel":
                notes = [(440.0, 0.08), (329.63, 0.11)]
            else:
                notes = [(659.25, 0.07), (783.99, 0.09)]
            segs = []
            for freq, dur in notes:
                t = np.linspace(0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
                env = np.minimum(1.0, np.minimum(t / 0.01, (dur - t) / 0.02))
                wave = 0.18 * env * np.sin(2.0 * np.pi * freq * t)
                segs.append(wave.astype(np.float32))
            pcm = np.concatenate(segs)
            self._play_pcm(pcm, sr=sr)

    def speak(self, text: str, voice: str = "eugene") -> None:
        cleaned = clean_for_tts(text)
        if not cleaned:
            return
        log.info("TTS normalized: %s", cleaned)
        if voice not in AVAILABLE_VOICES:
            voice = "eugene"
        if not self.loaded and not self.load():
            return
        with self._play_lock:
            self._stop_event.clear()
            for chunk in _split_chunks(cleaned):
                if self._stop_event.is_set():
                    break
                try:
                    with self._model_lock:
                        wav = self._model.apply_tts(
                            text=chunk,
                            speaker=voice,
                            sample_rate=SAMPLE_RATE,
                            put_accent=True,
                            put_yo=True,
                        )
                    pcm = wav.detach().cpu().numpy().astype(np.float32)
                    self._play_pcm(pcm, sr=SAMPLE_RATE)
                except Exception as e:
                    log.warning("TTS synthesis failed for chunk '%s': %s", chunk[:40], e)

    def speak_async(self, text: str, voice: str = "eugene") -> None:
        threading.Thread(target=self.speak, args=(text, voice), daemon=True).start()
