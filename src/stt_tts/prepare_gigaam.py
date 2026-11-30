"""Download and verify the upstream MIT-licensed GigaAM-v3 checkpoint."""
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

from .config import ROOT, configure

SOURCE = ROOT / "tools/gigaam"
REVISION = "7447938d791c4f3e643386ee22c33777004293a5"
MODEL_URL = "https://cdn.chatwm.opensmodel.sberdevices.ru/GigaAM/v3_e2e_rnnt.ckpt"


def download_weights(target):
    """Resume an interrupted CDN download and verify its declared length."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(MODEL_URL, method="HEAD")
    with urllib.request.urlopen(request, timeout=30) as response:
        expected = int(response.headers["Content-Length"])
    while (current := target.stat().st_size if target.exists() else 0) < expected:
        request = urllib.request.Request(MODEL_URL, headers={"Range": f"bytes={current}-"})
        with urllib.request.urlopen(request, timeout=60) as response:
            if response.status != 206 or not response.headers.get("Content-Range", "").startswith(f"bytes {current}-"):
                raise RuntimeError("Сервер GigaAM не подтвердил продолжение загрузки")
            with target.open("ab") as output:
                while data := response.read(1024 * 1024):
                    output.write(data)
        if target.stat().st_size == current:
            raise RuntimeError("Загрузка GigaAM остановилась")
    if target.stat().st_size != expected:
        raise RuntimeError("Размер весов GigaAM не совпадает с заявленным")


def main():
    configure()
    if not SOURCE.is_dir():
        raise RuntimeError("Не найден каталог исходников GigaAM в tools/gigaam.")
    actual = subprocess.check_output(["git", "-C", str(SOURCE), "rev-parse", "HEAD"], text=True).strip()
    if actual != REVISION:
        raise RuntimeError(f"Неожиданная версия исходников GigaAM: {actual}")
    sys.path.insert(0, str(SOURCE))
    from gigaam import _download_model, _download_tokenizer, _MODEL_HASHES, hash_path

    weights_dir = ROOT / "models/gigaam-v3"
    download_weights(weights_dir / "v3_e2e_rnnt.ckpt")
    name, weights = _download_model("v3_e2e_rnnt", str(weights_dir))
    tokenizer = _download_tokenizer(name, str(weights_dir))
    if hash_path(weights) != _MODEL_HASHES[name]:
        raise RuntimeError("Контрольная сумма весов GigaAM не совпала")
    manifest = {"model": "ai-sage/GigaAM-v3", "variant": name, "source": str(SOURCE),
                "source_revision": actual, "weights": weights, "tokenizer": tokenizer,
                "license": "MIT"}
    target = ROOT / "models/gigaam-v3.json"
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
