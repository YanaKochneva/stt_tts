"""T-one Russian streaming CTC model, using its small greedy ONNX path."""
import gc
import json
import sys
import threading
import time

from ..config import ROOT
from .asr import decode_audio


MODEL_ID = "t-tech/T-one"
MANIFEST = ROOT / "models/t-one.json"


def to_tone_audio(samples):
    """Convert the service's 16 kHz float audio to T-one's 8 kHz int32 PCM."""
    import numpy as np
    from scipy.signal import resample_poly

    downsampled = resample_poly(samples, 1, 2)
    return np.rint(np.clip(downsampled, -1, 1) * 32767).astype(np.int32)


class ToneEngine:
    def __init__(self):
        self.pipeline = None
        self.device = "cpu"
        self.state = "not_loaded"
        self.lock = threading.Lock()

    def unload(self):
        with self.lock:
            self.pipeline = None
            gc.collect()
            self.state = "not_loaded"

    def load(self):
        if self.pipeline is not None:
            return
        if not MANIFEST.is_file():
            raise RuntimeError("T-one не установлена. Запусти scripts/setup-t-one.ps1")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        source = manifest["source"]
        model_dir = ROOT / "models/t-one"
        if not (model_dir / "model.onnx").is_file():
            raise RuntimeError("Не найдены веса T-one. Запусти scripts/setup-t-one.ps1")
        if source not in sys.path:
            sys.path.insert(0, source)
        from tone import DecoderType, StreamingCTCPipeline

        self.state = "loading"
        try:
            self.pipeline = StreamingCTCPipeline.from_local(model_dir, decoder_type=DecoderType.GREEDY)
            self.state = "ready"
        except Exception:
            self.state = "error"
            raise

    def transcribe(self, audio_path, context=""):
        if context:
            raise ValueError("T-one без KenLM не поддерживает текстовую подсказку; убери context или выбери Qwen")
        samples = decode_audio(audio_path)
        audio = to_tone_audio(samples)
        with self.lock:
            self.load()
            started = time.perf_counter()
            phrases = self.pipeline.forward_offline(audio)
            segments = [{"start_seconds": phrase.start_time,
                         "end_seconds": phrase.end_time, "text": phrase.text}
                        for phrase in phrases]
            return {"text": " ".join(p["text"].strip() for p in segments if p["text"].strip()),
                    "language": "Russian", "model": MODEL_ID, "device": self.device,
                    "decoder": "greedy_without_kenlm", "language_mode": "russian",
                    "duration_seconds": round(len(samples) / 16000, 3),
                    "processing_seconds": round(time.perf_counter() - started, 3),
                    "segments": segments, "timestamp_type": "phrase_boundaries",
                    "scope": "audio_only", "simulated": False}

    def start_stream(self):
        import numpy as np
        with self.lock:
            self.load()
        return {"buffer": np.empty(0, dtype=np.int16), "state": None,
                "texts": [], "samples": 0, "processing": 0.0}

    def feed_stream(self, session, pcm16):
        import numpy as np
        if len(pcm16) % 2:
            raise ValueError("Неполный сэмпл PCM16")
        incoming = np.frombuffer(pcm16, dtype="<i2")
        session["samples"] += len(incoming)
        session["buffer"] = np.concatenate((session["buffer"], incoming))
        new_text = False
        chunk_size = 4800  # 300 ms at the API's 16 kHz input rate
        with self.lock:
            while len(session["buffer"]) >= chunk_size:
                chunk = session["buffer"][:chunk_size]
                session["buffer"] = session["buffer"][chunk_size:]
                audio = to_tone_audio(chunk.astype(np.float32) / 32768)
                started = time.perf_counter()
                phrases, session["state"] = self.pipeline.forward(audio, session["state"])
                session["processing"] += time.perf_counter() - started
                for phrase in phrases:
                    if phrase.text.strip():
                        session["texts"].append(phrase.text.strip())
                        new_text = True
        return " ".join(session["texts"]) if new_text else None

    def finish_stream(self, session):
        import numpy as np
        if len(session["buffer"]):
            padded = np.pad(session["buffer"], (0, 4800 - len(session["buffer"])))
            session["buffer"] = np.empty(0, dtype=np.int16)
            with self.lock:
                started = time.perf_counter()
                phrases, session["state"] = self.pipeline.forward(
                    to_tone_audio(padded.astype(np.float32) / 32768), session["state"])
                session["processing"] += time.perf_counter() - started
                session["texts"].extend(p.text.strip() for p in phrases if p.text.strip())
        with self.lock:
            started = time.perf_counter()
            phrases, session["state"] = self.pipeline.finalize(session["state"])
            session["processing"] += time.perf_counter() - started
            session["texts"].extend(p.text.strip() for p in phrases if p.text.strip())
        return {"text": " ".join(session["texts"]),
                "audio_seconds": round(session["samples"] / 16000, 3),
                "processing_seconds": round(session["processing"], 3)}
