"""Scarica i modelli per riconoscere chi parla in ``_build_speakers/`` (ignorata da git).

Servono alla build (li include nell'app) e a chi avvia dal codice (``engine.speaker_models_dir``);
lo lanciano anche ``install.sh`` e ``setup_windows.bat``.
Fonte: release GitHub di k2-fsa/sherpa-onnx. Ogni file è controllato con SHA-256; i file
già presenti e corretti non si riscaricano.

- pyannote-segmentation-3.0 (MIT): ``pyannote-segmentation-3-0/model.onnx`` (6 MB, dentro
  un archivio da 7 MB) e la sua licenza;
- 3D-Speaker CAM++ VoxCeleb (Apache 2.0): impronta della voce (30 MB).

Uso, dalla root:  .venv/bin/python tools/scarica_modelli_voci.py
"""

from __future__ import annotations

import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "_build_speakers"
BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"

SEGMENTATION_ARCHIVE = BASE + ("speaker-segmentation-models/"
                               "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2")
SEGMENTATION_FILES = {
    # nome nell'archivio → (percorso in DEST, SHA-256)
    "sherpa-onnx-pyannote-segmentation-3-0/model.onnx": (
        "pyannote-segmentation-3-0/model.onnx",
        "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"),
    "sherpa-onnx-pyannote-segmentation-3-0/LICENSE": (
        "pyannote-segmentation-3-0/LICENSE",
        "14d7016ad68e7394d6e6b78d96cc2ae431c905287b89674cfdf021e79e62b8ba"),
}
EMBEDDING = (BASE + "speaker-recongition-models/"
             "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
             "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
             "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ok(path: Path, digest: str) -> bool:
    return path.is_file() and _sha256(path.read_bytes()) == digest


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "videosrt-build"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except OSError as exc:  # rete assente o GitHub irraggiungibile: messaggio, non traceback
        sys.exit(f"❌  Download non riuscito ({exc}): {url}")


def _write(rel: str, data: bytes, digest: str) -> None:
    if _sha256(data) != digest:
        sys.exit(f"❌  SHA-256 diverso per {rel}: file non scritto")
    path = DEST / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    print(f"✓ {rel} ({len(data) / 1e6:.1f} MB)")


def main() -> int:
    if not all(_ok(DEST / rel, d) for rel, d in SEGMENTATION_FILES.values()):
        archive = _fetch(SEGMENTATION_ARCHIVE)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:bz2") as tar:
            for name, (rel, digest) in SEGMENTATION_FILES.items():
                member = tar.extractfile(name)
                if member is None:
                    sys.exit(f"❌  {name} non trovato nell'archivio")
                _write(rel, member.read(), digest)
    url, rel, digest = EMBEDDING
    if not _ok(DEST / rel, digest):
        _write(rel, _fetch(url), digest)
    print(f"Modelli delle voci pronti in {DEST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
