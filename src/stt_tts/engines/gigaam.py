"""Local GigaAM-v3 ASR adapter (upstream model and code are MIT licensed)."""
import gc
import json
import os
import sys
import threading
import time

from ..config import ROOT
from .asr import decode_audio


MODEL_ID = "ai-sage/GigaAM-v3"
MODEL_NAME = "v3_e2e_rnnt"
MANIFEST = ROOT / "models/gigaam-v3.json"
MAX_SEGMENT_SECONDS = 24


def segment_bounds(samples, sample_rate=16000):
    """Split long recordings near a quiet point, keeping every sample once."""
    import numpy as np

    total = len(samples)
    max_size = MAX_SEGMENT_SECONDS * sample_rate
    start = 0
    while total - start > max_size:
        target = start + 20 * sample_rate
        first = max(start + 16 * sample_rate, target - 3 * sample_rate)
        last = min(start + max_size, target + 3 * sample_rate)
        stride = sample_rate // 10
        candidates = range(first, last + 1, stride)
        boundary = min(candidates, key=lambda at: float(np.mean(np.square(samples[at - stride:at + stride]))))
        yield start, boundary
        start = boundary
    if start < total:
        yield start, total


class GigaAMEngine:
    def __init__(self):
        self.model = None
        self.device = None
        self.state = "not_loaded"
        self.lock = threading.Lock()

    def unload(self):
        with self.lock:
            if self.model is None:
                return
            import torch
            self.model = None
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            self.state = "not_loaded"

    def load(self):
        if self.model is not None:
            return
        if not MANIFEST.is_file():
            raise RuntimeError("GigaAM не настроена. Проверь models/gigaam-v3.json в каталоге данных.")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        source = manifest["source"]
        weights = manifest["weights"]
        if not os.path.isfile(weights) or not os.path.isdir(source):
            raise RuntimeError("Не найдены файлы GigaAM по путям из models/gigaam-v3.json.")
        if source not in sys.path:
            sys.path.insert(0, source)
        import gigaam
        import torch
        self.device = os.getenv("GIGAAM_DEVICE", "cuda" if torch.cuda.is_available() else "cpu")
        self.state = "loading"
        try:
            self.model = gigaam.load_model(MODEL_NAME, device=self.device,
                                           download_root=str(ROOT / "models/gigaam-v3"))
            self.state = "ready"
        except Exception:
            self.state = "error"
            raise

    def transcribe(self, audio_path, context=""):
        if context:
            raise ValueError("GigaAM не поддерживает текстовую подсказку; убери context или выбери Qwen")
        samples = decode_audio(audio_path)
        with self.lock:
            self.load()
            import torch
            started = time.perf_counter()
            segments = []
            with torch.inference_mode():
                for start, end in segment_bounds(samples):
                    wav = torch.from_numpy(samples[start:end]).to(self.device).to(self.model._dtype).unsqueeze(0)
                    length = torch.tensor([wav.shape[-1]], device=self.device)
                    encoded, encoded_len = self.model.forward(wav, length)
                    result, _ = self.model._decode(encoded, encoded_len, length)[0]
                    segments.append({"start_seconds": round(start / 16000, 3),
                                     "end_seconds": round(end / 16000, 3), "text": result})
            return {"text": " ".join(s["text"].strip() for s in segments if s["text"].strip()),
                    "language": "Russian", "model": MODEL_ID, "model_variant": MODEL_NAME,
                    "device": self.device,
                    "language_mode": "russian", "duration_seconds": round(len(samples) / 16000, 3),
                    "processing_seconds": round(time.perf_counter() - started, 3),
                    "segments": segments, "timestamp_type": "chunk_boundaries_not_word_alignment",
                    "scope": "audio_only", "simulated": False}
