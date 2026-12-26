"""
title: Голосовой бот (Discord / VB-Cable / Soundpad)
author: DSKirito
version: 1.0.0
description: Голосовой бот для Soundpad прямо в чате Open WebUI. Пишите идеи и контекст, управляйте прослушиванием, смотрите живую расшифровку разговора. Поддерживает локальную Qwen4 и любой OpenAI-совместимый облачный API (свой ключ задаётся в Valves).
"""

import asyncio
import json
import re
import time
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

HELP = (
    "**Голосовой бот (Discord / VB-Cable / Soundpad)** — команды:\n\n"
    "- `идея: текст` или `/idea текст` — подкинуть идею/контекст молча (не озвучивается, бот учтёт в следующем ответе)\n"
    "- `контекст: текст` или `/context текст` — задать постоянный контекст и роль бота (молча)\n"
    "- `контекст: сброс` — очистить постоянный контекст\n"
    "- `апи: URL | модель | ключ` или `/api ...` — сменить модель/API на лету\n"
    "- `старт` / `стоп` — включить/выключить прослушивание (уши)\n"
    "- `ответь` — бот отвечает голосом по текущему разговору\n"
    "- `лайв` или `/live` — живая расшифровка разговора в этом сообщении (остановите кнопкой Stop)\n"
    "- `покажи` — показать последние реплики разговора\n"
    "- `сброс подсказок` — удалить подкинутые идеи\n"
    "- `помощь` — эта справка\n\n"
    "Любое другое сообщение — бот сразу отвечает на него и произносит ответ в Soundpad."
)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(str(p.get("text", "")))
        return "\n".join(parts)
    return "" if content is None else str(content)


class Pipe:
    class Valves(BaseModel):
        soundpad_tool_url: str = Field(
            default="http://host.docker.internal:8089",
            description="Адрес локального движка Soundpad (soundpad-tool).",
        )
        llm_url: str = Field(
            default="http://127.0.0.1:8085/v1",
            description=(
                "OpenAI-совместимый API для ответов бота. Локальная Qwen4: http://127.0.0.1:8085/v1. "
                "Облако: DeepSeek https://api.deepseek.com/v1, OpenAI https://api.openai.com/v1, "
                "xAI https://api.x.ai/v1, Gemini https://generativelanguage.googleapis.com/v1beta/openai, "
                "OpenRouter https://openrouter.ai/api/v1."
            ),
        )
        llm_api_key: str = Field(
            default="",
            description="API-ключ облачного сервиса. Для локальной Qwen4 оставьте пустым. Пустое поле не стирает уже сохранённый ключ.",
        )
        llm_model: str = Field(
            default="Qwen4-35B-A3B-Uncensored-NVFP4",
            description="ID модели: Qwen4-35B-A3B-Uncensored-NVFP4, deepseek-chat, gpt-4o-mini, grok-3-mini, gemini-2.5-flash и т.п.",
        )
        custom_context: str = Field(
            default="",
            description="Постоянный контекст и роль бота. Например: мы играем в CS2, шути жёстко, говори коротко. Пустое поле не стирает контекст, заданный командой «контекст:».",
        )
        voice: str = Field(
            default="",
            description="Голос Silero: eugene, aidar, xenia, baya, kseniya. Пусто — не менять текущий.",
        )
        reply_mode: str = Field(
            default="",
            description="Режим автоответа: always (на каждую реплику), trigger (по слову «бот»), manual (только слушать). Пусто — не менять.",
        )
        think_mode: bool = Field(
            default=False,
            description="Умный режим: модель думает перед ответом (медленнее). Выключено — быстрый ответ.",
        )
        sync_think_mode: bool = Field(
            default=False,
            description="Служебное: применять think_mode из Valves. Включается само после первого сохранения Valves.",
        )
        barge_in: bool = Field(
            default=True,
            description="Разрешить перебивать бота голосом, пока он говорит.",
        )
        output_mode: str = Field(
            default="",
            description="vbcable | direct | soundpad. vbcable — микшер в памяти: микрофон и голос бота вместе идут в CABLE Input, бот слышен в наушниках, можно перебивать, без файлов и без Soundpad. direct — голос бота напрямую в наушники. soundpad — через Soundpad. Пусто — не менять.",
        )
        speak_replies: bool = Field(
            default=True,
            description="Озвучивать ответы бота в Soundpad, когда вы пишете ему в этом чате.",
        )
        show_voice_updates: bool = Field(
            default=True,
            description="Перед ответом показывать новые реплики голосового разговора ([Я], [Собеседник], [Бот]), появившиеся с прошлого сообщения.",
        )
        live_interval_seconds: float = Field(
            default=1.0,
            description="Как часто обновлять живую расшифровку в режиме «лайв», секунд.",
        )
        live_max_minutes: int = Field(
            default=30,
            description="Максимальная длительность режима «лайв», минут (потом он сам завершится).",
        )

    def __init__(self):
        self.valves = self.Valves()
        self._seen: dict[str, float] = {}
        self._last_synced: dict[str, Any] = {}

    def pipes(self):
        return [{"id": "soundpad_voice_bot", "name": "Голосовой бот (Discord / VB-Cable / Soundpad)"}]

    # ---------------- HTTP helpers ----------------
    def _base(self) -> str:
        return (self.valves.soundpad_tool_url or "http://host.docker.internal:8089").rstrip("/")

    async def _get(self, path: str) -> Any:
        async with httpx.AsyncClient(trust_env=False, timeout=15.0) as c:
            r = await c.get(self._base() + path)
            r.raise_for_status()
            return r.json()

    async def _post(self, path: str, body: Optional[dict] = None, timeout: float = 120.0) -> Any:
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as c:
            r = await c.post(self._base() + path, json=body or {})
            r.raise_for_status()
            return r.json()

    async def _sync_valves(self) -> None:
        v = self.valves
        body: dict[str, Any] = {}
        if (v.llm_url or "").strip():
            body["llm_url"] = v.llm_url.strip()
        if (v.llm_model or "").strip():
            body["llm_model"] = v.llm_model.strip()
        if (v.llm_api_key or "").strip():
            body["llm_api_key"] = v.llm_api_key.strip()
        if (v.custom_context or "").strip():
            body["custom_context"] = v.custom_context.strip()
        if (v.voice or "").strip():
            body["voice"] = v.voice.strip()
        mode = (v.reply_mode or "").strip().lower()
        if mode in ("always", "trigger", "manual", "listen"):
            body["reply_mode"] = mode
        # think_mode is a checkbox: only push it when it differs from what we pushed last time,
        # so toggling it in the fallback web page is not reverted.
        if "think_mode" not in self._last_synced or self._last_synced.get("think_mode") != bool(v.think_mode):
            if "think_mode" in self._last_synced or v.think_mode:
                body["think_mode"] = bool(v.think_mode)
            self._last_synced["think_mode"] = bool(v.think_mode)
        if "barge_in" not in self._last_synced or self._last_synced.get("barge_in") != bool(v.barge_in):
            if "barge_in" in self._last_synced or not v.barge_in:
                body["barge_in"] = bool(v.barge_in)
            self._last_synced["barge_in"] = bool(v.barge_in)
        om = (v.output_mode or "").strip().lower()
        if om in ("vbcable", "direct", "soundpad"):
            body["output_mode"] = om
        if not body:
            return
        try:
            await self._post("/ears/config", body, timeout=15.0)
        except Exception:
            pass

    # ---------------- formatting ----------------
    @staticmethod
    def _fmt_item(it: dict) -> str:
        label = it.get("label") or ""
        t = it.get("time_str") or ""
        text = (it.get("text") or "").replace("\n", " ")
        if it.get("source") == "hint" or label == "Подсказка боту":
            return f"💡 *{t} · Подсказка боту (не озвучивается):* {text}  "
        icon = {"Я": "🧑", "Собеседник": "🎧", "Бот": "🤖"}.get(label, "•")
        return f"{icon} *{t} · [{label}]:* {text}  "

    async def _new_voice_lines(self, chat_id: str) -> list[str]:
        try:
            ctx = await self._get("/ears/context?seconds=3600&limit=150")
        except Exception:
            return []
        items = ctx.get("items") or []
        last = self._seen.get(chat_id)
        newest = max([float(i.get("ts") or 0) for i in items], default=time.time())
        self._seen[chat_id] = max(newest, time.time() if last is None else newest)
        if last is None:
            return []
        fresh = [i for i in items if float(i.get("ts") or 0) > last]
        return [self._fmt_item(i) for i in fresh]

    def _mark_seen(self, chat_id: str) -> None:
        self._seen[chat_id] = time.time()

    # ---------------- live ----------------
    async def _live(self, chat_id: str):
        yield "🔴 **Живой разговор** — новые реплики появляются здесь сами. Чтобы остановить, нажмите Stop (квадрат) справа внизу, затем можно снова писать боту.\n\n"
        try:
            ctx = await self._get("/ears/context?seconds=900&limit=40")
            items = ctx.get("items") or []
        except Exception as e:
            yield f"Не удалось подключиться к движку Soundpad: {e}"
            return
        for it in items[-15:]:
            yield self._fmt_item(it) + "\n"
        last = max([float(i.get("ts") or 0) for i in items], default=0.0)
        deadline = time.monotonic() + max(1, int(self.valves.live_max_minutes)) * 60
        interval = max(0.5, float(self.valves.live_interval_seconds or 1.0))
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            try:
                ctx = await self._get("/ears/context?seconds=900&limit=60")
            except Exception:
                continue
            fresh = [i for i in (ctx.get("items") or []) if float(i.get("ts") or 0) > last]
            for it in fresh:
                last = max(last, float(it.get("ts") or 0))
                yield self._fmt_item(it) + "\n"
        self._seen[chat_id] = time.time()
        yield "\n⏹ Живой режим завершён по таймеру."

    # ---------------- commands ----------------
    @staticmethod
    def _match(text: str, prefixes: tuple[str, ...]) -> Optional[str]:
        low = text.lower()
        for p in prefixes:
            if low.startswith(p):
                return text[len(p):].strip()
        return None

    async def pipe(self, body: dict, __event_emitter__=None, __task__=None, __chat_id__=None, **kwargs):
        body = body or {}
        messages = body.get("messages") or []
        user_text = ""
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                user_text = _content_text(m.get("content")).strip()
                break

        # Служебные задачи Open WebUI (название чата, теги, подсказки) — не трогаем Soundpad.
        if __task__:
            if __task__ == "title_generation":
                short = re.sub(r"\s+", " ", user_text)[:40]
                return f"Голосовой бот: {short}" if short else "Голосовой бот (Discord / VB-Cable / Soundpad)"
            return ""

        chat_id = str(__chat_id__ or "default")
        await self._sync_valves()
        low = user_text.lower().strip(" .!")

        if low in ("помощь", "/help", "help", "?"):
            return HELP

        idea = self._match(user_text, ("идея:", "идея :", "/idea", "подсказка:", "/hint"))
        if idea is not None:
            if not idea:
                return "Напишите идею после «идея:», например: `идея: спроси у них про завтрашний рейд`."
            try:
                r = await self._post("/ears/hint", {"text": idea})
            except Exception as e:
                return f"Не удалось передать идею движку Soundpad: {e}"
            self._mark_seen(chat_id)
            return f"💡 Подкинул идею (не озвучено): *{idea}*\n\nБот учтёт её в следующем ответе голосом. Активных подсказок: {r.get('active_hints', '?')}."

        ctx_cmd = self._match(user_text, ("контекст:", "контекст :", "/context", "роль:", "персона:"))
        if ctx_cmd is not None:
            if ctx_cmd.lower() in ("сброс", "очистить", "clear", "reset", "-"):
                ctx_cmd = ""
            try:
                await self._post("/ears/config", {"custom_context": ctx_cmd})
            except Exception as e:
                return f"Не удалось сохранить контекст: {e}"
            if not ctx_cmd:
                return "🧹 Постоянный контекст бота очищен."
            return f"📌 Контекст и роль бота сохранены (не озвучено):\n\n> {ctx_cmd}"

        api_cmd = self._match(user_text, ("апи:", "апи :", "/api", "api:"))
        if api_cmd is not None:
            parts = [p.strip() for p in api_cmd.split("|")]
            upd: dict[str, Any] = {}
            if parts and parts[0]:
                if parts[0].lower() in ("сброс ключа", "очистить ключ"):
                    upd["clear_api_key"] = True
                else:
                    upd["llm_url"] = parts[0]
            if len(parts) > 1 and parts[1]:
                upd["llm_model"] = parts[1]
            if len(parts) > 2 and parts[2]:
                upd["llm_api_key"] = parts[2]
            if not upd:
                return "Формат: `апи: URL | модель | ключ`. Например: `апи: https://api.deepseek.com/v1 | deepseek-chat | ваш-ключ`"
            try:
                st = await self._post("/ears/config", upd)
                test = await self._post("/ears/test_llm", {}, timeout=90.0)
            except Exception as e:
                return f"Не удалось сохранить настройки API: {e}"
            key_info = f"ключ {st.get('api_key_masked')}" if st.get("has_api_key") else "без ключа"
            check = f"проверка OK, {test.get('latency_ms')} мс" if test.get("ok") else f"проверка не прошла: {test.get('error')}"
            return f"⚙️ API обновлён: {st.get('llm_url')} · {st.get('llm_model')} · {key_info}. {check}."

        if low in ("старт", "/start", "слушай", "начать слушать"):
            try:
                st = await self._post("/ears/start", {"source": "both", "auto_reply": True})
            except Exception as e:
                return f"Не удалось включить прослушивание: {e}"
            self._mark_seen(chat_id)
            return f"🎙️ Прослушивание включено, режим: {st.get('reply_mode')}, голос: {st.get('voice')}."

        if low in ("стоп", "/stop", "хватит слушать", "остановить"):
            try:
                await self._post("/ears/stop", {})
            except Exception as e:
                return f"Не удалось выключить прослушивание: {e}"
            return "⏹️ Прослушивание выключено."

        if low in ("сброс подсказок", "сбросить подсказки", "/clearhints"):
            try:
                await self._post("/ears/hints/clear", {})
            except Exception as e:
                return f"Ошибка: {e}"
            return "🧹 Подсказки сброшены."

        if low in ("покажи", "контекст", "что ты слышал", "покажи что ты услышал", "/show"):
            try:
                ctx = await self._get("/ears/context?seconds=900&limit=40")
                st = await self._get("/ears/status")
            except Exception as e:
                return f"Не удалось получить расшифровку: {e}"
            lines = [self._fmt_item(i) for i in (ctx.get("items") or [])[-25:]]
            self._mark_seen(chat_id)
            head = f"Слушает: {'да' if st.get('listening') else 'нет'} · режим: {st.get('reply_mode')} · модель: {st.get('llm_model')}\n\n"
            return head + ("\n".join(lines) if lines else "Пока ничего не услышано.")

        if low in ("лайв", "/live", "live", "живой режим", "эфир"):
            return self._live(chat_id)

        if low in ("ответь", "/reply", "ответь сейчас"):
            prefix = await self._new_voice_lines(chat_id) if self.valves.show_voice_updates else []
            try:
                r = await self._post("/ears/reply_now", {})
            except Exception as e:
                return f"Ошибка ответа: {e}"
            self._mark_seen(chat_id)
            reply = r.get("reply_text") or r.get("error") or "Ответ не получен."
            return ("\n".join(prefix) + "\n\n" if prefix else "") + f"🤖 {reply}"

        if not user_text:
            return "Напишите сообщение боту или «помощь»."

        # Обычное сообщение: показать новые голосовые реплики, ответить и озвучить в Soundpad.
        prefix_lines = await self._new_voice_lines(chat_id) if self.valves.show_voice_updates else []
        prefix = ("\n".join(prefix_lines) + "\n\n") if prefix_lines else ""

        async def _answer():
            try:
                r = await self._post(
                    "/ears/chat",
                    {"text": user_text, "speak": bool(self.valves.speak_replies)},
                    timeout=180.0,
                )
            except Exception as e:
                return f"⚠️ Движок Soundpad недоступен: {e}"
            if r.get("ok"):
                reply = r.get("reply_text") or ""
                t = r.get("last_timings") or {}
                tail = ""
                if t.get("llm_ms") is not None:
                    tail = f"\n\n<sub>LLM {t.get('llm_ms')} мс</sub>"
                spoken = "" if self.valves.speak_replies else " *(без озвучки)*"
                return f"🤖 {reply}{spoken}{tail}"
            if r.get("skipped"):
                return "⏳ Бот сейчас отвечает на другую реплику, повторите через пару секунд."
            return f"⚠️ Ошибка: {r.get('error') or r}"

        async def _stream():
            if prefix:
                yield prefix
            yield await _answer()
            self._mark_seen(chat_id)

        return _stream()
