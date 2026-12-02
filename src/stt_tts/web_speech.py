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
import shutil
import wave

from aiohttp import ClientError, ClientSession, ClientTimeout, web
from fastapi import HTTPException, UploadFile


@lru_cache(maxsize=1)
def synthesis():
    default = Path(__file__).with_name("speech_ui.py")
    path = Path(os.getenv("STT_V2_SPEECH_MODULE", str(default)))
    if not path.is_file():
        raise RuntimeError("Не найден модуль озвучки v2. Проверьте STT_V2_SPEECH_MODULE.")
    spec = importlib.util.spec_from_file_location("speech_ui_v2", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(text, voice, sample=None, reference_start=0, intonation='neutral', ssml=False, preview=False, qwen_options=None, timeline=None):
    model = synthesis()
    try:
        if sample is None:
            return model.speech(mode="preset", text=text, voice=voice, reference=None, reference_start=0,
                                intonation=intonation, ssml=ssml, preview=preview, timeline=timeline, **(qwen_options or {})).body
        upload = UploadFile(file=sample.file, filename=sample.filename)
        return model.speech(mode="clone", text=text, voice=voice, reference=upload, reference_start=reference_start,
                            ssml=ssml).body
    except HTTPException as exc:
        if exc.status_code in {400, 422}:
            raise ValueError(str(exc.detail)) from exc
        raise RuntimeError(str(exc.detail)) from exc


def detect_speakers(sample):
    engine = synthesis()
    project = engine.PROJECT
    with tempfile.TemporaryDirectory(prefix="stt-speakers-") as folder:
        folder = Path(folder)
        upload = folder / "input"
        audio = folder / "speech.wav"
        rttm = folder / "speakers.rttm"
        with upload.open("wb") as output:
            shutil.copyfileobj(sample.file, output)
        try:
            engine.run([str(engine.FFMPEG), "-nostdin", "-v", "error", "-i", str(upload),
                        "-vn", "-t", "601", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                        str(audio)], timeout=120)
        except RuntimeError as error:
            raise ValueError("Не удалось прочитать звуковую дорожку.") from error
        with wave.open(str(audio), "rb") as wav:
            duration = wav.getnframes() / wav.getframerate()
        if not 0 < duration <= 600:
            raise ValueError("Загрузите запись длительностью до 10 минут.")
        engine.run([str(project / "tools/nemo-speech/bin/nemo-speech.exe"), "diarize", str(audio),
                    "--model", str(project / "models/nemotron-3-diarization/Nemotron-3-Diarization.q8_0.gguf"),
                    "--device", "cpu", "--preset", "v3-offline", "--format", "rttm",
                    "--output", str(rttm)], timeout=900)
        raw = rttm.read_text(encoding="utf-8")
        segments = []
        for line in raw.splitlines():
            fields = line.split()
            if fields and fields[0] == "SPEAKER":
                start = float(fields[3])
                segments.append({"start": start, "end": round(start + float(fields[4]), 3),
                                 "speaker": fields[7]})
        return {"segments": sorted(segments, key=lambda row: row["start"]), "rttm": raw}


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
            qwen_options = {}
            if mode == "preset":
                try:
                    qwen_options = {"chunk_chars": int(form.get("chunk_chars", 100)),
                                    "temperature": float(form.get("temperature", 0.9)),
                                    "seed": int(form.get("seed", 42))}
                except (TypeError, ValueError) as error:
                    raise ValueError("Проверьте настройки стабильности озвучки.") from error
            await finish_worker(app[engine_key].unload)
            await finish_worker(app[gigaam_key].unload)
            timeline = [] if mode == 'preset' and form.get('editor') == 'true' else None
            wav = await finish_worker(render, text, str(form.get("voice", "Aiden")),
                                      sample if mode == "clone" else None, start,
                                      form.get("intonation", "neutral"),
                                      form.get("ssml") == "true", form.get("preview") == "true", qwen_options, timeline)
            if timeline is not None:
                return web.json_response({"wav": base64.b64encode(wav).decode("ascii"),
                                          "blocks": timeline}, headers={"Cache-Control": "no-store"})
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

    async def speakers(request):
        if app[state_key]["busy"]:
            return web.json_response({"error": "Сервис занят"}, status=429)
        app[state_key].update(busy=True, operation="speakers")
        try:
            sample = (await request.post()).get("audio")
            if not isinstance(sample, web.FileField):
                raise ValueError("Выберите аудио или видео.")
            return web.json_response(await finish_worker(detect_speakers, sample))
        finally:
            app[state_key].update(busy=False, operation=None)

    app.router.add_post("/api/v2/speakers", speakers)
    app.router.add_post("/api/v2/speech", speech)
    app.router.add_post("/api/v2/dialog", dialogue)
