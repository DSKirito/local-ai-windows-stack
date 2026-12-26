from __future__ import annotations

import collections
import datetime as dt
import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from agent import PCControlAgent
from config import AVAILABLE_VOICES, BASE_DIR, ConfigManager
from listener import GlobalHotkey, VoiceListener
from tools import PCToolbox, enable_dpi_awareness, DPI_AWARENESS
from tts import VoiceFeedback

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("pcvc.server")

config = ConfigManager()
tts = VoiceFeedback()

_log_lock = threading.Lock()
_action_log: collections.deque[dict[str, Any]] = collections.deque(maxlen=80)
_state_lock = threading.Lock()
_busy_thinking = False


def _append_log(kind: str, text: str, extra: Optional[dict[str, Any]] = None) -> None:
    entry: dict[str, Any] = {
        "ts": dt.datetime.now().strftime("%H:%M:%S"),
        "kind": kind,
        "text": text,
    }
    if extra:
        entry.update(extra)
    with _log_lock:
        _action_log.append(entry)


def _on_timer_fire(msg: str) -> None:
    _append_log("timer", msg)
    if config.get("chime_enabled", True):
        tts.play_chime("done")
    if config.get("tts_enabled", True):
        tts.speak(msg, voice=config.get("voice", "eugene"))


def _on_config_changed() -> None:
    _append_log("system", f"Имя ассистента изменено на «{config.get('assistant_name')}»")


toolbox = PCToolbox(config, on_timer_fire=_on_timer_fire, on_config_changed=_on_config_changed)
agent = PCControlAgent(config, toolbox)


def _run_command_sync(text: str, source: str = "text", speak: Optional[bool] = None) -> dict[str, Any]:
    global _busy_thinking
    do_speak = config.get("tts_enabled", True) if speak is None else bool(speak)
    _append_log("user", text, {"source": source})
    with _state_lock:
        _busy_thinking = True
    try:
        res = agent.run_command(text)
    except Exception as e:
        log.exception("Agent error")
        res = {"ok": False, "reply": f"Ошибка агента: {e}", "tool_calls": [], "latency_ms": 0, "pending_action": None}
    finally:
        with _state_lock:
            _busy_thinking = False

    _append_log(
        "assistant",
        res.get("reply", ""),
        {
            "tool_calls": res.get("tool_calls", []),
            "latency_ms": res.get("latency_ms", 0),
            "pending_action": res.get("pending_action"),
        },
    )
    if res.get("pending_action") and config.get("chime_enabled", True) and do_speak:
        tts.play_chime("confirm")
    stop_after = toolbox.consume_stop_listening()
    if do_speak and res.get("reply"):
        if stop_after:
            def _speak_then_stop() -> None:
                tts.speak(res["reply"], voice=config.get("voice", "eugene"))
                listener.stop()
                _append_log("system", "Микрофон выключен по команде stop_listening")
            threading.Thread(target=_speak_then_stop, daemon=True).start()
        else:
            tts.speak_async(res["reply"], voice=config.get("voice", "eugene"))
    elif stop_after:
        listener.stop()
        _append_log("system", "Микрофон выключен по команде stop_listening")
    return res


def _handle_confirm(approve: bool, source: str = "ui", speak: Optional[bool] = None) -> dict[str, Any]:
    do_speak = config.get("tts_enabled", True) if speak is None else bool(speak)
    if approve:
        res = toolbox.confirm_pending()
        if res.get("ok"):
            msg = "Выполнено."
            if "closed" in res:
                msg = f"Закрыто: {', '.join(res['closed'])}."
            elif "trashed" in res:
                msg = f"Перемещено в корзину: {res['trashed']}."
            elif "action" in res:
                msg = f"Действие {res['action']} запущено."
            elif "stdout" in res and res["stdout"].strip():
                msg = f"Команда выполнена: {res['stdout'].strip()[:200]}"
        else:
            msg = f"Не удалось выполнить: {res.get('error', 'ошибка')}"
        _append_log("confirm", f"Подтверждено ({source}): {msg}", {"result": res})
        if do_speak:
            tts.speak_async(msg, voice=config.get("voice", "eugene"))
        return {"ok": res.get("ok", False), "message": msg, "result": res}
    else:
        pa = toolbox.cancel_pending()
        msg = "Отменено." if pa else "Нет активного действия."
        _append_log("cancel", f"Отменено ({source})" if pa else msg)
        if config.get("chime_enabled", True) and do_speak and pa:
            tts.play_chime("cancel")
        if do_speak and pa:
            tts.speak_async("Отменено.", voice=config.get("voice", "eugene"))
        return {"ok": True, "message": msg, "cancelled": bool(pa)}


def _on_voice_command(text: str, source: str) -> None:
    threading.Thread(target=_run_command_sync, args=(text, source, None), daemon=True).start()


def _on_voice_confirm(approve: bool) -> None:
    threading.Thread(target=_handle_confirm, args=(approve, "voice", None), daemon=True).start()


def _on_wake_armed() -> None:
    _append_log("system", "Слушаю команду...")
    if config.get("chime_enabled", True):
        threading.Thread(target=tts.play_chime, args=("wake",), daemon=True).start()


listener = VoiceListener(
    config=config,
    on_command=_on_voice_command,
    on_confirm_voice=_on_voice_confirm,
    has_pending_confirm=lambda: toolbox.get_pending() is not None,
    on_wake_armed=_on_wake_armed,
)

def _on_hotkey() -> None:
    # Hotkey also brings listening back after stop_listening.
    if not listener.listening:
        listener.start()
    listener.arm()


hotkey_mgr = GlobalHotkey(on_trigger=_on_hotkey)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    enable_dpi_awareness()
    log.info("DPI awareness: %s", DPI_AWARENESS)
    # Preload Silero TTS & Whisper, start hotkey & mic listener
    threading.Thread(target=tts.load, daemon=True).start()
    hotkey_mgr.start(str(config.get("hotkey", "ctrl+alt+space")))
    if config.get("listen_on_start", True):
        threading.Thread(target=listener.start, daemon=True).start()
    _append_log("system", f"Модуль запущен. Ассистент: {config.get('assistant_name')}")
    yield
    listener.stop()
    hotkey_mgr.stop()
    tts.stop()


app = FastAPI(title="PC Voice Control", lifespan=lifespan)


class CommandReq(BaseModel):
    text: str
    speak: Optional[bool] = None


class ConfirmReq(BaseModel):
    approve: bool
    speak: Optional[bool] = None


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = BASE_DIR / "ui.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/status")
def api_status() -> JSONResponse:
    pending = toolbox.get_pending()
    if pending:
        state = "confirming"
    elif _busy_thinking:
        state = "thinking"
    elif listener.is_armed():
        state = "armed"
    elif listener.listening:
        state = "listening"
    else:
        state = "idle"

    with _log_lock:
        logs = list(_action_log)

    return JSONResponse({
        "state": state,
        "listening": listener.listening,
        "armed_remaining_sec": round(max(0.0, listener.armed_until - time.time()), 1),
        "mic_name": listener.mic_name,
        "mic_error": listener.last_error,
        "whisper_loaded": listener.whisper_loaded,
        "tts_loaded": tts.loaded,
        "hotkey": config.get("hotkey"),
        "hotkey_ok": hotkey_mgr.registered,
        "hotkey_error": hotkey_mgr.error,
        "last_heard": listener.last_heard,
        "last_stt_ms": listener.last_stt_ms,
        "pending_action": pending.to_dict() if pending else None,
        "config": config.snapshot(mask_key=True),
        "available_voices": AVAILABLE_VOICES,
        "log": logs[-40:],
    })


@app.post("/api/config")
def api_config(patch: dict[str, Any]) -> JSONResponse:
    old_hk = config.get("hotkey")
    updated = config.update(patch)
    new_hk = config.get("hotkey")
    if new_hk != old_hk:
        hotkey_mgr.start(str(new_hk))
    _append_log("system", f"Настройки обновлены (имя: {updated['assistant_name']}, хоткей: {updated['hotkey']})")
    return JSONResponse({
        "ok": True,
        "config": updated,
        "hotkey_ok": hotkey_mgr.registered,
        "hotkey_error": hotkey_mgr.error,
    })


@app.post("/api/command")
def api_command(req: CommandReq) -> JSONResponse:
    text = req.text.strip()
    if not text:
        return JSONResponse({"ok": False, "error": "Пустая команда"}, status_code=400)
    res = _run_command_sync(text, source="text", speak=req.speak)
    return JSONResponse(res)


@app.post("/api/confirm")
def api_confirm(req: ConfirmReq) -> JSONResponse:
    res = _handle_confirm(req.approve, source="ui", speak=req.speak)
    return JSONResponse(res)


@app.post("/api/listen/start")
def api_listen_start() -> JSONResponse:
    ok = listener.start()
    return JSONResponse({"ok": ok, "listening": listener.listening, "mic_name": listener.mic_name, "error": listener.last_error})


@app.post("/api/listen/stop")
def api_listen_stop() -> JSONResponse:
    listener.stop()
    return JSONResponse({"ok": True, "listening": False})


@app.post("/api/arm")
def api_arm() -> JSONResponse:
    if not listener.listening:
        listener.start()
    listener.arm()
    return JSONResponse({"ok": True, "armed_remaining_sec": round(max(0.0, listener.armed_until - time.time()), 1)})


@app.post("/api/tts/stop")
def api_tts_stop() -> JSONResponse:
    tts.stop()
    return JSONResponse({"ok": True})


@app.post("/api/llm/test")
def api_llm_test() -> JSONResponse:
    return JSONResponse(agent.test_connection())


@app.post("/api/history/clear")
def api_history_clear() -> JSONResponse:
    agent.clear_history()
    with _log_lock:
        _action_log.clear()
    _append_log("system", "История очищена")
    return JSONResponse({"ok": True})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8090, log_level="info")
