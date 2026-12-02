"""Local browser interface for the approved synthesis models."""

import json
import logging
import os
import re
import statistics
import subprocess
import tempfile
import wave
from pathlib import Path
from threading import Lock
from typing import Annotated
from xml.etree import ElementTree

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response

PROJECT = Path(os.environ.get("STT_TTS_DATA_ROOT", "D:/Games/STT_TTS_project"))
CLI = PROJECT / "tools/audio.cpp-v0.9.6-vulkan/audiocpp_cli.exe"
FFMPEG = PROJECT / "tools/ffmpeg.exe"
MODELS = PROJECT / "models"
QWEN = MODELS / ("qwen3-tts-1.7b-customvoice/Qwen3-TTS-12Hz-1.7B-CustomVoice-GGUF/"
                 "qwen3-tts-12hz-1.7b-customvoice-q8_0.gguf")
VOX = MODELS / "voxcpm2-gguf/voxcpm2-Q4_K.gguf"
VOICES = ("Aiden", "Ryan", "Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ono_Anna", "Sohee")
INTONATIONS = {
    "neutral": "",
    "calm": "Speak calmly and evenly.",
    "friendly": "Speak warmly and conversationally.",
    "strict": "Speak firmly, with a stern and authoritative tone.",
    "angry": ("Deliver the entire text in a controlled, angry and authoritative tone. "
              "Keep a consistent pitch range, speaking pace and intensity across sentences. "
              "Use restrained emphasis and avoid sudden shouting or stretching individual words."),
}
CORPORATE_STYLE = {
    "instruction": "Read as a calm corporate safety narrator. Give commands clearly and firmly.",
    "training": "Read as a patient corporate trainer. Use a measured, clear pace.",
    "announcement": "Read as a professional announcer. Sound engaged and composed.",
}
for preset, instruction in CORPORATE_STYLE.items():
    INTONATIONS[preset] = instruction + (
        " Keep a consistent pace, pitch range and intensity. Emphasize only key phrases. "
        "Avoid dramatic pauses, sudden shouting or stretching individual words."
    )
PRONUNCIATION_FILE = Path(__file__).with_name("corporate_pronunciation.json")
MAX_UPLOAD = 25 * 1024 * 1024
REFERENCE_SECONDS = 9
QWEN_CHUNK_CHARS = 100
VOX_SENTENCES_PER_CHUNK = 3
app = FastAPI()
synthesis_lock = Lock()
LOG = logging.getLogger(__name__)


def run(command, timeout):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stdout.decode("utf-8", errors="replace").strip()[-650:])


def run_synthesis(arguments, output_dir):
    gpu = [str(CLI), "--backend", "vulkan", "--device", "1", "--threads", "6"]
    cpu = [str(CLI), "--backend", "cpu", "--threads", "6"]
    source_index = arguments.index("--batch-text-file") + 1
    lines = Path(arguments[source_index]).read_text(encoding="utf-8").splitlines()
    done = 0
    is_qwen = "qwen3_tts" in arguments
    for backend, label in ((gpu, "gpu"), (gpu, "gpu-retry"), (cpu, "cpu")):
        if label == "gpu-retry" and not is_qwen and not done:
            continue
        attempt = output_dir / label
        attempt.mkdir()
        remaining = lines[done:]
        groups = [[line] for line in remaining]
        if is_qwen and label == "gpu-retry":
            groups = [split_speech(line, 75) for line in remaining]
        source = attempt / "remaining.txt"
        source.write_text("\n".join(text for group in groups for text in group) + "\n", encoding="utf-8")
        options = arguments.copy()
        options[source_index] = str(source)
        failure = None
        try:
            run(backend + options + ["--out-dir", str(attempt)], timeout=3600 if label == "cpu" else 1800)
        except RuntimeError as error:
            if label == "cpu" or not any(hint in str(error) for hint in (
                "ErrorOutOfDeviceMemory", "failed to allocate Qwen3 speech decoder graph",
                "failed to allocate VoxCPM2 AudioVAE graph",
            )):
                raise
            failure = error
        index = 1
        for group in groups:
            parts = [attempt / f"line_{i}.wav" for i in range(index, index + len(group))]
            try:
                for part in parts:
                    with wave.open(str(part), "rb") as wav:
                        frames = wav.getnframes()
                        if not frames or len(wav.readframes(frames)) != frames * wav.getsampwidth() * wav.getnchannels():
                            raise ValueError("Неполный WAV")
            except (OSError, EOFError, ValueError, wave.Error):
                break
            done += 1
            index += len(group)
            target = output_dir / f"line_{done}.wav"
            if len(parts) == 1:
                parts[0].replace(target)
            else:
                join_wav(parts, target)
        if done == len(lines):
            LOG.info("Синтез готов: %d фрагментов, завершён на %s.", done, label)
            return output_dir
        if failure is None:
            raise RuntimeError(f"Движок вернул только {done} из {len(lines)} WAV-фрагментов.")
        LOG.warning("Недостаточно VRAM (%s). Сохранено %d/%d фрагментов, продолжу с оставшихся.",
                    label, done, len(lines))


def split_speech(text, max_chars):
    chunks = []
    for paragraph in text.splitlines():
        normalized = " ".join(paragraph.split())
        for sentence in re.split(r'(?<=[.!?…])\s+|(?<=[.!?…][»”"])\s+', normalized):
            while len(sentence) > max_chars:
                window = sentence[:max_chars + 1]
                boundaries = list(re.finditer(r"[,;:](?= )|(?<= )[—–](?= )", window))
                natural = next((m.end() for m in reversed(boundaries) if m.end() >= max_chars // 2), None)
                split_at = natural or window.rfind(" ")
                if split_at <= 0:
                    split_at = max_chars
                chunks.append(sentence[:split_at].rstrip())
                sentence = sentence[split_at:].lstrip()
            if sentence:
                chunks.append(sentence)
    return chunks


def split_qwen_speech(text, max_chars):
    if max_chars == QWEN_CHUNK_CHARS:
        return split_speech(text, max_chars)
    chunks = []
    for paragraph in text.splitlines():
        current = ""
        for sentence in split_speech(paragraph, max_chars):
            combined = f"{current} {sentence}".strip()
            if len(combined) > max_chars:
                chunks.append(current)
                current = sentence
            else:
                current = combined
        if current:
            chunks.append(current)
    return chunks


def level_speech_tempo(chunks, parts):
    rates = {}
    for index, (text, path) in enumerate(zip(chunks, parts, strict=True)):
        words = len(re.findall(r"\b\w+\b", text))
        if words >= 4:
            with wave.open(str(path), "rb") as wav:
                seconds = wav.getnframes() / wav.getframerate()
            if seconds > 0:
                rates[index] = words / seconds
    if len(rates) < 3:
        return parts
    median = statistics.median(rates.values())
    result = list(parts)
    for index, rate in rates.items():
        if rate < median * 0.75:
            path = parts[index]
            adjusted = path.with_name(f"{path.stem}-tempo.wav")
            speed = min(1.12, median / rate)
            run([str(FFMPEG), "-nostdin", "-v", "error", "-i", str(path),
                 "-af", f"atempo={speed:.3f}", "-c:a", "pcm_s16le", str(adjusted)], timeout=120)
            result[index] = adjusted
    return result


def split_clone_speech(text):
    if not text.strip():
        return []
    sentences = re.split(r"(?<=[.!?…])\s+", " ".join(text.split()))
    return [" ".join(sentences[i:i + VOX_SENTENCES_PER_CHUNK])
            for i in range(0, len(sentences), VOX_SENTENCES_PER_CHUNK)]


def ssml_chunks(markup, split_text=None, normalize=lambda text: text):
    if split_text is None:
        def split_text(text):
            return split_speech(text, QWEN_CHUNK_CHARS)
    if "<!" in markup:
        raise ValueError("Объявления XML в SSML не поддерживаются.")
    try:
        root = ElementTree.fromstring(markup)
    except ElementTree.ParseError as error:
        raise ValueError(f"Проверьте разметку SSML: {error}.") from error
    namespace = "{http://www.w3.org/2001/10/synthesis}"
    if root.tag not in ("speak", namespace + "speak"):
        raise ValueError("Поместите текст внутрь <speak>…</speak>.")
    chunks, pauses = [], {}
    text = [normalize(root.text or "")]
    for tag in root:
        name = tag.tag.removeprefix(namespace)
        if len(tag) == 0 and name == "sub" and set(tag.attrib) == {"alias"} and tag.attrib["alias"].strip():
            text.append(tag.attrib["alias"])
        elif len(tag) == 0 and name == "break" and not (tag.text or "").strip() and set(tag.attrib) == {"time"}:
            match = re.fullmatch(r"(\d{1,5}(?:\.\d{1,3})?)(ms|s)", tag.attrib["time"])
            if not match:
                raise ValueError('Укажите паузу, например <break time="300ms"/>.')
            duration = round(float(match[1]) * (1000 if match[2] == "s" else 1))
            chunks.extend(split_text("".join(text)))
            pauses[len(chunks)] = pauses.get(len(chunks), 0) + duration
            if pauses[len(chunks)] > 10_000:
                raise ValueError("Пауза должна быть не длиннее 10 секунд.")
            text.clear()
        else:
            raise ValueError(f"Тег или параметры <{name}> не поддерживаются. Доступны <sub> и <break>.")
        text.append(normalize(tag.tail or ""))
    chunks.extend(split_text("".join(text)))
    if not chunks:
        raise ValueError("Введите текст для озвучки внутри <speak>.")
    if sum(pauses.values()) > 60_000:
        raise ValueError("Общая длительность пауз должна быть не больше минуты.")
    return chunks, pauses


def corporate_normalizer():
    from stt_tts.text_normalization import normalize_for_tts

    dictionary = json.loads(PRONUNCIATION_FILE.read_text(encoding="utf-8"))
    if not isinstance(dictionary, dict) or any(not isinstance(v, str) or not v.strip() for v in dictionary.values()):
        raise ValueError("Проверьте корпоративный словарь произношения.")
    terms = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(dictionary, key=len, reverse=True))) + r")(?!\w)") if dictionary else None

    def normalize(text):
        text = normalize_for_tts(text)
        return terms.sub(lambda match: dictionary[match[0]], text) if terms else text

    return normalize


def join_wav(parts, output, pauses=None):
    pauses = pauses or {}
    with wave.open(str(output), "wb") as target:
        for index, part in enumerate(parts):
            with wave.open(str(part), "rb") as source:
                channels, width, rate = source.getparams()[:3]
                if index == 0:
                    target.setparams(source.getparams())
                elif target.getparams()[:3] != (channels, width, rate):
                    raise ValueError("Форматы аудиофрагментов различаются.")
                if not source.getnframes():
                    raise ValueError("Один из аудиофрагментов пуст.")
                pause_ms = pauses.get(index, 80 if index else 0)
                target.writeframes(bytes(rate * pause_ms // 1000 * channels * width))
                target.writeframes(source.readframes(source.getnframes()))
        target.writeframes(bytes(rate * pauses.get(index + 1, 0) // 1000 * channels * width))


def denoise_wav(source, output, normalize_volume=False):
    filters = "highpass=f=65,afftdn=nr=8:nf=-47:gs=8"
    if normalize_volume:
        filters += ",dynaudnorm=f=500:g=9:p=0.84:m=2:r=0.13,alimiter=limit=0.89:level=0:latency=1"
    run([str(FFMPEG), "-nostdin", "-v", "error", "-i", str(source),
         "-af", filters,
         "-c:a", "pcm_s16le", str(output)], timeout=120)


@app.get("/", response_class=HTMLResponse)
def page():
    return Path(__file__).with_suffix(".html").read_text(encoding="utf-8")


@app.get("/api/voices")
def voices():
    return VOICES


@app.post("/api/speech")
def speech(
    mode: str = Form(),
    text: str = Form(max_length=16000),
    voice: str = Form("Aiden"),
    reference: UploadFile | None = File(None),
    reference_start: float = Form(0, ge=0, allow_inf_nan=False),
    intonation: Annotated[str, Form()] = "neutral",
    ssml: Annotated[bool, Form()] = False,
    preview: Annotated[bool, Form()] = False,
    chunk_chars: Annotated[int, Form()] = QWEN_CHUNK_CHARS,
    temperature: Annotated[float, Form()] = 0.9,
    seed: Annotated[int, Form()] = 42,
    timeline=None,
):
    if mode not in {"preset", "clone"} or not text.strip():
        raise HTTPException(422, "Выберите режим и введите текст.")
    if mode == "preset" and voice not in VOICES:
        raise HTTPException(422, "Выберите голос из списка.")
    if mode == "preset" and intonation not in INTONATIONS:
        raise HTTPException(422, "Выберите интонацию из списка.")
    if mode == "preset" and (chunk_chars not in (100, 160, 220) or temperature not in (0.65, 0.75, 0.9)
                             or not 0 <= seed <= 4294967295):
        raise HTTPException(422, "Проверьте длину блока, температуру и номер дубля.")
    if mode == "clone" and reference is None:
        raise HTTPException(422, "Добавьте аудиообразец голоса.")
    pauses = {}
    try:
        normalize = corporate_normalizer() if mode == "preset" and intonation in CORPORATE_STYLE else str
        def split_text(value):
            return split_clone_speech(value) if mode == "clone" else split_qwen_speech(value, chunk_chars)
        if ssml:
            chunks, pauses = ssml_chunks(text, split_text, normalize)
        else:
            chunks = split_text(normalize(text))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if preview and mode == "preset" and len(chunks) > 3:
        chunks = chunks[:3]
        pauses = {i: duration for i, duration in pauses.items() if i < 3}
    if not synthesis_lock.acquire(blocking=False):
        raise HTTPException(409, "Озвучка уже выполняется.")
    try:
        with tempfile.TemporaryDirectory(prefix="voice-service-v2-") as directory:
            scratch = Path(directory)
            source = scratch / "text.txt"
            source.write_text("\n".join(chunks) + "\n", encoding="utf-8")
            command = ["--batch-text-file", str(source)]
            if mode == "preset":
                command += ["--task", "tts", "--family", "qwen3_tts", "--model", str(QWEN),
                            "--speaker", voice, "--language", "russian", "--seed", str(seed),
                            "--temperature", str(temperature),
                            "--text-chunk-size", str(chunk_chars + 10), "--text-chunk-mode", "endline"]
                if INTONATIONS[intonation]:
                    command += ["--instruct", INTONATIONS[intonation]]
            else:
                data = reference.file.read(MAX_UPLOAD + 1)
                if not data or len(data) > MAX_UPLOAD:
                    raise HTTPException(422, "Размер аудиообразца должен быть от 1 байта до 25 МБ.")
                uploaded = scratch / "reference-upload"
                uploaded.write_bytes(data)
                sample = scratch / "reference.wav"
                try:
                    run([str(FFMPEG), "-nostdin", "-v", "error", "-ss", str(reference_start), "-i", str(uploaded),
                         "-t", str(REFERENCE_SECONDS), "-ac", "1", "-ar", "16000", str(sample)], timeout=60)
                    with wave.open(str(sample), "rb") as wav:
                        if not wav.getnframes():
                            raise HTTPException(422, "После указанного начала в файле нет звука.")
                except (RuntimeError, subprocess.TimeoutExpired) as error:
                    raise HTTPException(422, "Не удалось прочитать аудиообразец.") from error
                command += ["--task", "clon", "--family", "voxcpm2", "--model", str(VOX),
                            "--voice-ref", str(sample), "--seed", "1234",
                            "--text-chunk-size", str(max(map(len, chunks)))]
            audio_dir = run_synthesis(command, scratch)
            output = audio_dir / "line_1.wav"
            parts = [audio_dir / f"line_{i}.wav" for i in range(1, len(chunks) + 1)]
            if len(chunks) > 1 or pauses:
                if mode == "preset":
                    parts = level_speech_tempo(chunks, parts)
                output = scratch / "speech.wav"
                join_wav(parts, output, pauses)
            cleaned = scratch / "speech-clean.wav"
            denoise_wav(output, cleaned, normalize_volume=mode == "preset")
            with wave.open(str(cleaned), "rb") as wav:
                if not wav.getnframes():
                    raise ValueError("Получен пустой WAV.")
                total_frames = wav.getnframes()
                rate = wav.getframerate()
            if timeline is not None and mode == "preset":
                cursor = 0
                for i, (chunk, part) in enumerate(zip(chunks, parts, strict=True)):
                    cursor += rate * pauses.get(i, 80 if i else 0) // 1000
                    with wave.open(str(part), "rb") as wav:
                        end = cursor + wav.getnframes()
                    timeline.append({"text": chunk, "start": cursor, "end": end})
                    cursor = end
                if cursor + rate * pauses.get(len(parts), 0) // 1000 != total_frames:
                    raise ValueError("Границы фрагментов не совпали с итоговым WAV.")
            return Response(cleaned.read_bytes(), media_type="audio/wav")
    except subprocess.TimeoutExpired as error:
        raise HTTPException(504, "Синтез превысил время ожидания.") from error
    except (OSError, RuntimeError, ValueError, wave.Error) as error:
        if "encoder sample capacity exceeded" in str(error):
            raise HTTPException(422, "VoxCPM2 не приняла длину образца. Загрузите более короткий фрагмент речи.") from error
        raise HTTPException(503, f"Синтез не завершился. {error}") from error
    finally:
        synthesis_lock.release()
