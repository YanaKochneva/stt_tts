"""Web entry points for the v2 speech models."""
import asyncio
import base64
import contextlib
from functools import lru_cache
import importlib.util
import os
import math
from pathlib import Path
import tempfile

from aiohttp import ClientError, ClientSession, ClientTimeout, web
from fastapi import HTTPException, UploadFile


@lru_cache(maxsize=1)
def synthesis():
    default = Path.home() / "Documents/ChatGPT/stt/voice-service-v2/speech_ui.py"
    path = Path(os.getenv("STT_V2_SPEECH_MODULE", str(default)))
    if not path.is_file():
        raise RuntimeError("Не найден модуль озвучки v2. Проверьте STT_V2_SPEECH_MODULE.")
    spec = importlib.util.spec_from_file_location("speech_ui_v2", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(text, voice, sample=None, reference_start=0):
    model = synthesis()
    try:
        if sample is None:
            return model.speech(mode="preset", text=text, voice=voice, reference=None, reference_start=0).body
        upload = UploadFile(file=sample.file, filename=sample.filename)
        return model.speech(mode="clone", text=text, voice=voice, reference=upload, reference_start=reference_start).body
    except HTTPException as exc:
        if exc.status_code in {400, 422}:
            raise ValueError(str(exc.detail)) from exc
        raise RuntimeError(str(exc.detail)) from exc


async def finish_worker(function, *arguments):
    task = asyncio.create_task(asyncio.to_thread(function, *arguments))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await task
        raise


def register_web_speech(app, state_key, gigaam_key, engine_key):
    async def speech(request):
        if app[state_key]["busy"]:
            return web.json_response({"error": "Сервис занят"}, status=429)
        app[state_key].update(busy=True, operation="tts")
        try:
            form = await request.post()
            text = form.get("text")
            sample = form.get("reference")
            if not isinstance(text, str) or not text.strip() or len(text) > 16000:
                raise ValueError("Введите текст до 16 000 символов.")
            if sample is not None and not isinstance(sample, web.FileField):
                raise ValueError("Выберите аудиообразец.")
            mode = form.get("mode", "clone" if sample is not None else "preset")
            if mode not in ("preset", "clone"):
                raise ValueError("Выберите режим синтеза.")
            if mode == "clone" and sample is None:
                raise ValueError("Добавьте аудиообразец.")
            start = 0.0
            if mode == "clone":
                try:
                    start = float(form.get("reference_start", 0))
                except (TypeError, ValueError) as error:
                    raise ValueError("Укажите начало образца в секундах.") from error
                if not math.isfinite(start) or start < 0:
                    raise ValueError("Начало образца должно быть неотрицательным.")
            wav = await finish_worker(render, text, str(form.get("voice", "Aiden")),
                                      sample if mode == "clone" else None, start)
            return web.Response(body=wav, content_type="audio/wav", headers={"Cache-Control": "no-store"})
        finally:
            app[state_key].update(busy=False, operation=None)

    async def dialogue(request):
        url = os.getenv("STT_NOTEBOOK_LLM_BASE_URL", "").strip()
        model = os.getenv("STT_NOTEBOOK_LLM_MODEL", "").strip()
        if not url or not model:
            raise RuntimeError("Задайте STT_NOTEBOOK_LLM_BASE_URL и STT_NOTEBOOK_LLM_MODEL перед запуском сервера.")
        if app[state_key]["busy"]:
            return web.json_response({"error": "Сервис занят"}, status=429)
        app[state_key].update(busy=True, operation="dialog")
        try:
            form = await request.post()
            audio = form.get("audio")
            if not isinstance(audio, web.FileField):
                raise ValueError("Запишите реплику с микрофона.")
            data = audio.file.read(8 * 1024 * 1024 + 1)
            if not data or len(data) > 8 * 1024 * 1024:
                raise ValueError("Размер записи должен быть от 1 байта до 8 МиБ.")
            try:
                import json
                history = json.loads(str(form.get("history", "[]")))
            except ValueError as exc:
                raise ValueError("Некорректная история диалога.") from exc
            if not isinstance(history, list) or len(history) > 12 or any(
                not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}
                or not isinstance(item.get("content"), str) or len(item["content"]) > 4000 for item in history
            ):
                raise ValueError("Некорректная история диалога.")
            with tempfile.TemporaryDirectory(prefix="stt-web-dialog-") as folder:
                clip = Path(folder) / "turn.media"
                clip.write_bytes(data)
                await finish_worker(app[engine_key].unload)
                text = (await finish_worker(app[gigaam_key].transcribe, clip))["text"].strip()
            if not text:
                raise ValueError("Речь не распознана.")
            messages = [{"role": "system", "content": "Отвечай по-русски короткими фразами для озвучивания."}]
            messages.extend({"role": item["role"], "content": item["content"]} for item in history)
            messages.append({"role": "user", "content": text})
            token = os.getenv("STT_NOTEBOOK_LLM_API_KEY", "")
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            try:
                async with ClientSession(timeout=ClientTimeout(total=90)) as client:
                    async with client.post(url.rstrip("/") + "/chat/completions", headers=headers,
                                           json={"model": model, "messages": messages}) as response:
                        response.raise_for_status()
                        answer = (await response.json())["choices"][0]["message"]["content"]
            except (ClientError, asyncio.TimeoutError, KeyError, IndexError, TypeError, ValueError) as exc:
                raise RuntimeError("LLM не вернул ответ. Проверьте настройки сервиса.") from exc
            if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
                raise RuntimeError("LLM вернул пустой или слишком длинный ответ.")
            await finish_worker(app[gigaam_key].unload)
            wav = await finish_worker(render, answer, "Aiden")
            return web.json_response({"text": text, "answer": answer, "wav": base64.b64encode(wav).decode("ascii")})
        finally:
            app[state_key].update(busy=False, operation=None)

    app.router.add_post("/api/v2/speech", speech)
    app.router.add_post("/api/v2/dialog", dialogue)
