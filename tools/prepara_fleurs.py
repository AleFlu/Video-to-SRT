"""Prepara clip di prova da FLEURS italiano (Google, CC-BY 4.0) per ``benchmark.py``.

Scarica solo l'inizio dell'archivio audio di test (fino a ``--mb`` MB, lettura in streaming),
unisce le frasi in clip da circa 2 minuti con 1 s di silenzio tra l'una e l'altra e scrive
per ogni clip il riferimento ``riferimenti/<clip>.srt`` con la trascrizione originale
(punteggiatura e maiuscole comprese). Clip lunghe come i video veri: il prompt iniziale di
Whisper agisce solo sui primi 30 s, frasi isolate ne esagererebbero l'effetto.

Uso (dalla root):
    .venv/bin/python -I tools/prepara_fleurs.py ~/Downloads/fleurs_it/clip --mb 50
"""

from __future__ import annotations

import argparse
import csv
import struct
import sys
import tarfile
import urllib.request
import wave
from pathlib import Path

import numpy as np

BASE = "https://huggingface.co/datasets/google/fleurs/resolve/main/data/it_it/"
RATE = 16000
GAP_S = 1.0


class _Capped:
    """File in lettura che si ferma dopo ``limit`` byte (download parziale)."""

    def __init__(self, raw, limit: int):
        self.raw, self.left = raw, limit

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        n = self.left if n < 0 else min(n, self.left)
        data = self.raw.read(n)
        self.left -= len(data)
        return data


def read_float_wav(data: bytes) -> np.ndarray:
    """WAV mono float32 o PCM 16 bit → array float32."""
    fmt = struct.unpack_from("<HHI", data, 20)
    pos = 12
    while pos < len(data) - 8:
        cid, size = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        if cid == b"data":
            body = data[pos + 8:pos + 8 + size]
            break
        pos += 8 + size
    else:
        raise ValueError("chunk data mancante")
    if fmt[1] != 1 or fmt[2] != RATE:
        raise ValueError(f"formato inatteso: {fmt}")
    if fmt[0] == 3:
        return np.frombuffer(body, dtype="<f4").astype(np.float32)
    return np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768.0


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def fetch(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "bench"}))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("uscita", type=Path)
    ap.add_argument("--mb", type=float, default=50, help="massimo da scaricare dell'audio")
    ap.add_argument("--clip-s", type=float, default=120, help="durata indicativa di una clip")
    args = ap.parse_args()
    out = args.uscita.expanduser()
    (out / "riferimenti").mkdir(parents=True, exist_ok=True)

    text = {}
    with fetch(BASE + "test.tsv") as r:
        rows = csv.reader(r.read().decode("utf-8").splitlines(), delimiter="\t",
                          quoting=csv.QUOTE_NONE)
        for row in rows:
            text[row[1]] = row[2]

    sentences = []
    with fetch(BASE + "audio/test.tar.gz") as r:
        stream = _Capped(r, int(args.mb * 1024 * 1024))
        try:
            with tarfile.open(fileobj=stream, mode="r|gz") as tar:
                for m in tar:
                    name = m.name.rsplit("/", 1)[-1]
                    if m.isfile() and name in text:
                        sentences.append((read_float_wav(tar.extractfile(m).read()), text[name]))
        except (tarfile.ReadError, EOFError, ValueError) as e:
            if not sentences:
                raise
            print(f"download fermato al limite ({type(e).__name__})", file=sys.stderr)

    gap = np.zeros(int(GAP_S * RATE), dtype=np.float32)
    clips, cur = [], []
    for audio, raw in sentences:
        cur.append((audio, raw))
        if sum(len(a) for a, _ in cur) / RATE + GAP_S * len(cur) >= args.clip_s:
            clips.append(cur)
            cur = []
    if cur:
        clips.append(cur)

    total_words = 0
    for i, clip in enumerate(clips, 1):
        name = f"fleurs_{i:02d}"
        parts, srt, t = [gap], [], GAP_S
        for n, (audio, raw) in enumerate(clip, 1):
            dur = len(audio) / RATE
            srt.append(f"{n}\n{srt_time(t)} --> {srt_time(t + dur)}\n{raw}\n")
            parts += [audio, gap]
            t += dur + GAP_S
            total_words += len(raw.split())
        pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype("<i2")
        with wave.open(str(out / f"{name}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(pcm.tobytes())
        (out / "riferimenti" / f"{name}.srt").write_text("\n".join(srt), encoding="utf-8")
    secs = sum(len(a) for a, _ in sentences) / RATE
    print(f"{len(sentences)} frasi, {len(clips)} clip, {secs / 60:.1f} min di parlato, "
          f"{total_words} parole → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
