"""Download the Apache-2.0 T-one ONNX acoustic model without the large KenLM."""
import hashlib
import json
import subprocess

from huggingface_hub import hf_hub_download

from .config import ROOT, configure


MODEL_ID = "t-tech/T-one"
MODEL_REVISION = "106f3b0b32a9e107eb613312e4ebc61ff3d53926"
SOURCE_REVISION = "3c5b6c015038173840e62cea99e10cdb1c759116"
SHA256 = "707e4a282d5036304a0b8603ad83945840c3075f53c49911ef88c19bcc5a7d52"


def main():
    configure()
    source = ROOT / "tools/t-one"
    if not source.is_dir():
        raise RuntimeError("Сначала запусти scripts/setup-t-one.ps1")
    actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if actual != SOURCE_REVISION:
        raise RuntimeError(f"Неожиданная версия кода T-one: {actual}")
    model_dir = ROOT / "models/t-one"
    model_dir.mkdir(parents=True, exist_ok=True)
    path = hf_hub_download(MODEL_ID, "model.onnx", revision=MODEL_REVISION, local_dir=model_dir)
    with open(path, "rb") as weights:
        digest = hashlib.file_digest(weights, "sha256").hexdigest()
    if digest != SHA256:
        raise RuntimeError("Контрольная сумма весов T-one не совпала")
    manifest = {"model": MODEL_ID, "revision": MODEL_REVISION,
                "source": str(source), "source_revision": actual,
                "weights": path, "sha256": digest, "decoder": "greedy_without_kenlm",
                "license": "apache-2.0"}
    target = ROOT / "models/t-one.json"
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
