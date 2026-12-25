"""
title: Гибрид: Облако + Локальная
author: DSKirito
version: 1.0.0
description: Двухшаговая связка облачной и локальной модели. Режим 1: облако составляет план, локальная модель выполняет задачу. Режим 2: локальная модель пишет черновик, облако проверяет и исправляет его. Работает с любым OpenAI-совместимым облачным API (DeepSeek, OpenAI, xAI, Gemini, OpenRouter).
"""

import inspect
import json
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field


MODE_PLAN = "plan-execute"
MODE_REVIEW = "draft-review"

PLAN_SYSTEM = (
    "Ты опытный планировщик и архитектор. По истории диалога и последнему запросу пользователя "
    "составь краткий, конкретный пошаговый план решения задачи: архитектура, требования, "
    "ключевые шаги, важные детали и возможные подводные камни. "
    "Не пиши целиком итоговый результат (код, текст, документ), если только он не очень короткий. "
    "Пиши план на языке последнего запроса пользователя."
)

EXECUTE_SYSTEM = (
    "Ниже приведён план, который составила облачная модель для последнего запроса пользователя. "
    "Выполни задачу пользователя полностью и тщательно, следуя этому плану. "
    "Не пересказывай план и не описывай, что собираешься сделать: сразу дай готовый итоговый результат "
    "(код, текст, решение) целиком. Если какой-то пункт плана ошибочен, исправь его и сделай правильно. "
    "Отвечай на языке последнего запроса пользователя.\n\n"
    "=== ПЛАН ОБЛАЧНОЙ МОДЕЛИ ===\n{plan}\n=== КОНЕЦ ПЛАНА ==="
)

DRAFT_SYSTEM = (
    "Выполни последний запрос пользователя полностью и тщательно. "
    "Дай готовый итоговый результат целиком, без лишних вступлений. "
    "Отвечай на языке последнего запроса пользователя."
)

REVIEW_SYSTEM = (
    "Ты строгий и внимательный рецензент. Ниже дан черновик ответа, который подготовила локальная модель "
    "на запрос пользователя. Проверь черновик на ошибки, баги, логические пробелы и неточности. "
    "Верни итоговый, исправленный и улучшенный ответ целиком (не список замечаний). "
    "Если черновик хороший, верни его, при необходимости слегка улучшив. "
    "В самом конце, если ты что-то исправил, кратко (1-3 пункта) отметь, что было исправлено; "
    "если исправлений не было, коротко напиши, что черновик проверен и ошибок не найдено. "
    "Отвечай на языке последнего запроса пользователя."
)

NO_KEY_MESSAGE = (
    "Облачный API-ключ не задан.\n\n"
    "Откройте Панель администратора → Функции → «Гибрид: Облако + Локальная» → "
    "значок шестерёнки (Valves) и вставьте ключ в поле CLOUD_API_KEY. "
    "Там же можно указать CLOUD_API_URL и CLOUD_MODEL."
)


class Pipe:
    class Valves(BaseModel):
        LOCAL_API_URL: str = Field(
            default="http://host.docker.internal:8085/v1",
            description="Адрес локального OpenAI-совместимого API (llama-swap).",
        )
        LOCAL_API_KEY: str = Field(
            default="local",
            description="Ключ локального API (для llama-swap обычно local).",
        )
        LOCAL_MODEL: str = Field(
            default="Qwen4-35B-A3B-Uncensored-NVFP4",
            description="Имя локальной модели в llama-swap.",
        )
        CLOUD_API_URL: str = Field(
            default="https://api.deepseek.com/v1",
            description=(
                "Базовый адрес облачного OpenAI-совместимого API. Примеры: "
                "DeepSeek https://api.deepseek.com/v1, OpenAI https://api.openai.com/v1, "
                "xAI https://api.x.ai/v1, Gemini https://generativelanguage.googleapis.com/v1beta/openai, "
                "OpenRouter https://openrouter.ai/api/v1."
            ),
        )
        CLOUD_API_KEY: str = Field(
            default="",
            description="Ключ облачного API. Пока пусто, гибридные модели не работают.",
            json_schema_extra={"input": {"type": "password"}},
        )
        CLOUD_MODEL: str = Field(
            default="deepseek-chat",
            description=(
                "Имя облачной модели. Примеры: deepseek-chat, gpt-4o, grok-4, "
                "gemini-2.5-pro, deepseek/deepseek-chat."
            ),
        )
        SHOW_INTERMEDIATE: bool = Field(
            default=True,
            description="Показывать промежуточный результат (план или черновик) в сворачиваемом блоке.",
        )
        TIMEOUT_SECONDS: int = Field(
            default=300,
            description="Тайм-аут ожидания ответа каждой модели, в секундах.",
        )

    def __init__(self):
        self.type = "manifold"
        self.valves = self.Valves()

    def pipes(self):
        return [
            {"id": MODE_PLAN, "name": "Гибрид: Облако планирует -> Локальная делает"},
            {"id": MODE_REVIEW, "name": "Гибрид: Локальная делает -> Облако проверяет"},
        ]

    # ---------- helpers ----------

    @staticmethod
    def _normalize_url(url: str) -> str:
        url = (url or "").strip().rstrip("/")
        suffix = "/chat/completions"
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
        return url

    @staticmethod
    def _detect_mode(body: dict) -> str:
        model = str((body or {}).get("model") or "")
        tail = model.rsplit(".", 1)[-1]
        if tail == MODE_REVIEW or model.endswith(MODE_REVIEW):
            return MODE_REVIEW
        return MODE_PLAN

    @staticmethod
    def _clean_messages(messages: Any) -> list:
        cleaned = []
        for m in messages or []:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            if role not in ("system", "user", "assistant"):
                continue
            content = m.get("content")
            if content is None:
                content = ""
            if isinstance(content, list):
                parts = []
                for p in content:
                    if isinstance(p, str):
                        parts.append({"type": "text", "text": p})
                    elif isinstance(p, dict) and p.get("type") == "text":
                        parts.append({"type": "text", "text": str(p.get("text", ""))})
                    elif isinstance(p, dict) and p.get("type") == "image_url":
                        parts.append(p)
                content = parts if any(isinstance(p, dict) and p.get("type") == "image_url" for p in parts) else "\n".join(
                    p.get("text", "") for p in parts
                )
            cleaned.append({"role": role, "content": content})
        return cleaned

    @staticmethod
    def _text_only(messages: list) -> list:
        out = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, list):
                texts = [p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text"]
                if any(isinstance(p, dict) and p.get("type") == "image_url" for p in c):
                    texts.append("[изображение]")
                c = "\n".join(t for t in texts if t)
            out.append({"role": m["role"], "content": c})
        return out

    @staticmethod
    def _extract_text(data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = "\n".join(
                str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type", "text") == "text"
            )
        if isinstance(content, str) and content.strip():
            return content.strip()
        text = choices[0].get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
        reasoning = msg.get("reasoning_content") or msg.get("reasoning")
        if isinstance(reasoning, str) and reasoning.strip() and not (isinstance(content, str) and content.strip()):
            # Модель рассуждений не вернула content: лучше отдать рассуждение, чем пустоту.
            return reasoning.strip()
        return ""

    def _redact(self, text: str) -> str:
        text = str(text or "")
        for secret in (self.valves.CLOUD_API_KEY, self.valves.LOCAL_API_KEY):
            if secret and len(secret) >= 4:
                text = text.replace(secret, "***")
        return text

    @staticmethod
    def _short_error(response: httpx.Response) -> str:
        try:
            data = response.json()
            err = data.get("error") if isinstance(data, dict) else None
            if isinstance(err, dict):
                msg = err.get("message") or err.get("detail") or ""
            elif isinstance(err, str):
                msg = err
            elif isinstance(data, dict):
                msg = data.get("message") or data.get("detail") or ""
            else:
                msg = ""
            if isinstance(msg, (dict, list)):
                msg = json.dumps(msg, ensure_ascii=False)
        except Exception:
            msg = response.text or ""
        msg = " ".join(str(msg).split())
        return msg[:300]

    async def _chat(self, who: str, base_url: str, api_key: str, model: str, messages: list) -> str:
        url = self._normalize_url(base_url) + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {"model": model, "messages": messages, "stream": False}
        try:
            timeout = float(self.valves.TIMEOUT_SECONDS or 300)
        except Exception:
            timeout = 300.0
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=30.0)) as client:
                response = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException:
            raise RuntimeError(f"Превышено время ожидания ответа от {who} ({int(timeout)} с). Модель: {model}.")
        except httpx.RequestError as e:
            raise RuntimeError(
                self._redact(f"Не удалось подключиться к {who} ({self._normalize_url(base_url)}): {type(e).__name__}.")
            )
        if response.status_code >= 400:
            detail = self._redact(self._short_error(response))
            if response.status_code in (401, 403):
                msg = f"Ошибка авторизации (HTTP {response.status_code}) при обращении к {who}. Проверьте API-ключ и доступ к модели {model}."
            elif response.status_code == 404:
                msg = f"Получен ответ HTTP 404 от {who}. Проверьте адрес API (CLOUD_API_URL / LOCAL_API_URL) и имя модели {model}."
            elif response.status_code == 429:
                msg = f"Получен ответ HTTP 429 от {who}: превышен лимит запросов или закончился баланс."
            else:
                msg = f"Получен ответ HTTP {response.status_code} от {who}."
            if detail:
                msg += f" Сообщение: {detail}"
            raise RuntimeError(msg)
        try:
            data = response.json()
        except Exception:
            raise RuntimeError(f"Получен ответ не в формате JSON от {who}.")
        if isinstance(data, dict) and data.get("error") and not data.get("choices"):
            raise RuntimeError(f"Ошибка от {who}: {self._redact(self._short_error(response))}")
        text = self._extract_text(data)
        if not text:
            raise RuntimeError(f"Получен пустой ответ от {who} (модель {model}).")
        return text

    async def _status(self, emitter, description: str, done: bool = False):
        if emitter is None:
            return
        try:
            res = emitter({"type": "status", "data": {"description": description, "done": done}})
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    @staticmethod
    def _details(summary: str, text: str) -> str:
        safe = text.replace("</details>", "&lt;/details&gt;").replace("<details", "&lt;details")
        return f"<details>\n<summary>{summary}</summary>\n\n{safe}\n\n</details>\n\n"

    def _cloud_label(self) -> str:
        return self.valves.CLOUD_MODEL or "облако"

    def _local_label(self) -> str:
        return self.valves.LOCAL_MODEL or "локальная"

    # ---------- main ----------

    async def pipe(self, body: dict, __event_emitter__=None, __task__=None, **kwargs) -> str:
        body = body or {}
        history = self._clean_messages(body.get("messages"))
        mode = self._detect_mode(body)

        # Служебные задачи Open WebUI (название чата, теги и т.п.) выполняет только локальная модель,
        # чтобы не тратить облачные токены и не запускать два шага.
        if __task__:
            try:
                return await self._chat(
                    "локальной модели",
                    self.valves.LOCAL_API_URL,
                    self.valves.LOCAL_API_KEY,
                    self.valves.LOCAL_MODEL,
                    self._text_only(history),
                )
            except RuntimeError as e:
                return f"Ошибка: {e}"

        if not (self.valves.CLOUD_API_KEY or "").strip():
            await self._status(__event_emitter__, "Не задан облачный API-ключ", True)
            return NO_KEY_MESSAGE

        show = bool(self.valves.SHOW_INTERMEDIATE)

        if mode == MODE_PLAN:
            return await self._plan_execute(history, show, __event_emitter__)
        return await self._draft_review(history, show, __event_emitter__)

    async def _plan_execute(self, history: list, show: bool, emitter) -> str:
        await self._status(emitter, f"Шаг 1/2: облачная модель ({self._cloud_label()}) составляет план...")
        plan_messages = [{"role": "system", "content": PLAN_SYSTEM}] + self._text_only(history)
        try:
            plan = await self._chat(
                "облачной модели",
                self.valves.CLOUD_API_URL,
                self.valves.CLOUD_API_KEY.strip(),
                self.valves.CLOUD_MODEL,
                plan_messages,
            )
        except RuntimeError as e:
            await self._status(emitter, "Ошибка на шаге 1/2", True)
            return f"Ошибка на шаге 1/2 (план от облачной модели): {e}"

        await self._status(emitter, f"Шаг 2/2: локальная модель ({self._local_label()}) выполняет задачу по плану...")
        exec_messages = [{"role": "system", "content": EXECUTE_SYSTEM.replace("{plan}", plan)}] + history
        try:
            result = await self._chat(
                "локальной модели",
                self.valves.LOCAL_API_URL,
                self.valves.LOCAL_API_KEY,
                self.valves.LOCAL_MODEL,
                exec_messages,
            )
        except RuntimeError as e:
            await self._status(emitter, "Ошибка на шаге 2/2", True)
            err = f"Ошибка на шаге 2/2 (локальная модель): {e}"
            if show:
                return self._details(f"План от облачной модели ({self._cloud_label()})", plan) + err
            return err

        await self._status(emitter, "Готово: план от облака, выполнение локальной моделью", True)
        if show:
            return self._details(f"План от облачной модели ({self._cloud_label()})", plan) + result
        return result

    async def _draft_review(self, history: list, show: bool, emitter) -> str:
        await self._status(emitter, f"Шаг 1/2: локальная модель ({self._local_label()}) готовит черновик...")
        draft_messages = [{"role": "system", "content": DRAFT_SYSTEM}] + history
        try:
            draft = await self._chat(
                "локальной модели",
                self.valves.LOCAL_API_URL,
                self.valves.LOCAL_API_KEY,
                self.valves.LOCAL_MODEL,
                draft_messages,
            )
        except RuntimeError as e:
            await self._status(emitter, "Ошибка на шаге 1/2", True)
            return f"Ошибка на шаге 1/2 (черновик локальной модели): {e}"

        await self._status(emitter, f"Шаг 2/2: облачная модель ({self._cloud_label()}) проверяет черновик...")
        review_messages = (
            [{"role": "system", "content": REVIEW_SYSTEM}]
            + self._text_only(history)
            + [
                {"role": "assistant", "content": draft},
                {
                    "role": "user",
                    "content": "Проверь черновик выше и верни итоговый исправленный ответ целиком.",
                },
            ]
        )
        try:
            final = await self._chat(
                "облачной модели",
                self.valves.CLOUD_API_URL,
                self.valves.CLOUD_API_KEY.strip(),
                self.valves.CLOUD_MODEL,
                review_messages,
            )
        except RuntimeError as e:
            await self._status(emitter, "Ошибка на шаге 2/2", True)
            note = f"Ошибка на шаге 2/2 (проверка облачной моделью): {e}\n\nНиже черновик локальной модели без проверки.\n\n"
            return note + draft

        await self._status(emitter, "Готово: черновик локальной модели, проверка облаком", True)
        if show:
            return self._details(f"Черновик локальной модели ({self._local_label()})", draft) + final
        return final
