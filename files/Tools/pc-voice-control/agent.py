from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from config import ConfigManager
from tools import PCToolbox, TOOL_SCHEMAS

log = logging.getLogger("pcvc.agent")


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


class PCControlAgent:
    def __init__(self, config: ConfigManager, toolbox: PCToolbox):
        self.config = config
        self.toolbox = toolbox
        self._lock = threading.Lock()
        self._history: list[dict[str, Any]] = []  # rolling last ~10 user/assistant pairs

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()

    def _build_system_prompt(self) -> str:
        name = self.config.get("assistant_name", "Джарвис")
        return (
            f"Ты — {name}, умный голосовой ассистент управления Windows 11 ПК пользователя. "
            "Ты умеешь планировать многошаговые действия и вызывать инструменты (tools) последовательно до полного выполнения задачи.\n"
            "Правила:\n"
            "1. Всегда отвечай на чистом, естественном русском языке — кратко и по делу (1–3 предложения), потому что твой ответ озвучивается голосом. Не используй звёздочки, markdown-разметку и лишние вводные вроде «Конечно!» или «Отличный вопрос!».\n"
            "2. Для любых действий на ПК обязательно вызывай подходящие инструменты. Если задача состоит из нескольких шагов (например, открыть окно, подождать или найти файл и открыть его), выполняй шаги последовательно.\n"
            "3. Правило экрана: если пользователь ссылается на то, что сейчас на экране («включи первый трек», «открой это», «нажми туда», «закрой это окно», «что на экране», «ты не включил»), ВСЕГДА сначала вызови take_screenshot, посмотри, что открыто прямо сейчас, и взаимодействуй с этим через click_screen, focus_window или press_hotkey. НИКОГДА не открывай новый web_search или open_url, если пользователь имеет в виду то, что уже на экране.\n"
            "4. Координаты click_screen передавай в пространстве скриншота, которое видно на линейках сверху и слева у take_screenshot. Масштабирование к реальному разрешению монитора выполняется автоматически.\n"
            "5. Если пользователь просит включить конкретную песню или видео по названию («включи <название> на YouTube»), вызови play_youtube. Если же он просит включить то, что уже видно на экране, не ищи заново — кликни по элементу на скриншоте.\n"
            "6. Если пользователь просит поменять твоё имя (например «теперь тебя зовут Пятница»), вызови rename_assistant.\n"
            "7. Для опасных действий (закрытие приложений/игр, выключение/перезагрузка/сон, удаление в корзину, PowerShell) просто вызови соответствующий инструмент — система сама запросит у пользователя подтверждение и вернёт status='confirmation_required'. В этом случае кратко озвучь подтверждение.\n"
            "8. Никогда не утверждай, что изменил громкость, открыл или закрыл приложение, кликнул или перестал слушать, если ты НЕ вызвал соответствующий инструмент в этом ходе и не получил ok: true. Если пользователь просит изменить громкость («поставь громкость на максимум»), ВСЕГДА вызови set_volume (percent или level, для максимума 100).\n"
            "9. Если пользователь говорит «стоп», «хватит», «отключись», «выключи микрофон», «усни», ВСЕГДА вызови stop_listening. Не говори просто «я затих», оставаясь активным.\n"
            "10. Если инструмент вернул ошибку, объясни причину коротко и предложи понятное решение."
        )

    def _make_client(self, url: str) -> httpx.Client:
        # Local llama-swap/Basalt bypasses proxy; external cloud APIs use Windows system proxy
        return httpx.Client(trust_env=not _is_local_url(url), timeout=httpx.Timeout(90.0, connect=10.0))

    def _call_llm(self, messages: list[dict[str, Any]], use_tools: bool = True) -> dict[str, Any]:
        base_url = str(self.config.get("llm_url", "http://127.0.0.1:8085/v1")).rstrip("/")
        model = str(self.config.get("llm_model", "Qwen4-35B-A3B-Uncensored-NVFP4")).strip()
        api_key = str(self.config.get("llm_api_key", "") or "").strip()
        effort = str(self.config.get("reasoning_effort", "high") or "").strip()

        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.4,
            "max_tokens": 1024,
        }
        if use_tools:
            payload["tools"] = TOOL_SCHEMAS
            payload["tool_choice"] = "auto"
        if effort and effort != "default":
            payload["reasoning_effort"] = effort

        with self._make_client(endpoint) as client:
            resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code == 400 and "reasoning_effort" in payload:
                # Some cloud endpoints don't accept reasoning_effort; retry cleanly without it
                payload.pop("reasoning_effort", None)
                resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:300]}")
            return resp.json()

    def test_connection(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            data = self._call_llm(
                [
                    {"role": "system", "content": "Ответь одним словом: Готов."},
                    {"role": "user", "content": "Проверка связи"},
                ],
                use_tools=False,
            )
            msg = data["choices"][0]["message"].get("content", "")
            return {
                "ok": True,
                "reply": (msg or "").strip(),
                "latency_ms": round((time.perf_counter() - t0) * 1000),
                "model": self.config.get("llm_model"),
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "latency_ms": round((time.perf_counter() - t0) * 1000)}

    def run_command(self, user_text: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        max_steps = int(self.config.get("max_tool_steps", 8))
        tool_trace: list[dict[str, Any]] = []
        pending_prompt: str | None = None

        with self._lock:
            messages: list[dict[str, Any]] = [{"role": "system", "content": self._build_system_prompt()}]
            messages.extend(self._history[-20:])
            messages.append({"role": "user", "content": user_text})

            final_reply = ""
            for step in range(max_steps):
                data = self._call_llm(messages, use_tools=True)
                choice = data["choices"][0]
                msg = choice["message"]
                tool_calls = msg.get("tool_calls") or []
                content = (msg.get("content") or "").strip()

                if not tool_calls:
                    final_reply = content or "Готово."
                    break

                # Append assistant message with tool_calls
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.get("content"),
                    "tool_calls": tool_calls,
                }
                messages.append(assistant_msg)

                vision_b64: str | None = None
                vision_meta: tuple[int, int] = (0, 0)
                vision_img: tuple[int, int] = (0, 0)

                for tc in tool_calls:
                    tc_id = tc.get("id") or f"call_{step}"
                    fn_info = tc.get("function") or {}
                    fn_name = fn_info.get("name", "")
                    raw_args = fn_info.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except Exception:
                        parsed_args = {}

                    t_tool = time.perf_counter()
                    result = self.toolbox.execute_tool(fn_name, parsed_args)
                    dt_ms = round((time.perf_counter() - t_tool) * 1000)

                    # Extract vision image if present
                    res_for_json = dict(result)
                    if "_vision_image_b64" in res_for_json:
                        vision_b64 = res_for_json.pop("_vision_image_b64")
                        vision_meta = (
                            int(res_for_json.get("screen_width", 0)),
                            int(res_for_json.get("screen_height", 0)),
                        )
                        vision_img = (
                            int(res_for_json.get("image_width", 0)),
                            int(res_for_json.get("image_height", 0)),
                        )

                    tool_trace.append({
                        "tool": fn_name,
                        "args": parsed_args,
                        "result": res_for_json,
                        "ms": dt_ms,
                    })

                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": fn_name,
                        "content": json.dumps(res_for_json, ensure_ascii=False),
                    })

                    if res_for_json.get("status") == "confirmation_required":
                        pending_prompt = res_for_json.get("confirmation_prompt")

                if pending_prompt:
                    final_reply = pending_prompt
                    break

                # Inject vision image into next LLM turn
                if vision_b64:
                    w, h = vision_meta
                    messages.append({
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    f"Вот скриншот экрана. Размер изображения, которое ты видишь: "
                                    f"{vision_img[0]}x{vision_img[1]}. "
                                    f"Реальный монитор: {w}x{h}. "
                                    "Координаты для click_screen бери в пространстве этого изображения по линейкам сверху и слева. "
                                    "Масштабирование к монитору автоматическое. "
                                    "Если пользователь просит открыть или включить то, что уже на экране, кликни по этому элементу и не запускай новый поиск."
                                ),
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{vision_b64}"},
                            },
                        ],
                    })
            else:
                final_reply = final_reply or "Достигнут лимит шагов выполнения команды."

            # Update rolling text history (compact, without huge base64 images)
            self._history.append({"role": "user", "content": user_text})
            self._history.append({"role": "assistant", "content": final_reply})
            if len(self._history) > 20:
                self._history = self._history[-20:]

        latency_ms = round((time.perf_counter() - t0) * 1000)
        pending = self.toolbox.get_pending()
        return {
            "ok": True,
            "reply": final_reply,
            "tool_calls": tool_trace,
            "latency_ms": latency_ms,
            "pending_action": pending.to_dict() if pending else None,
        }
