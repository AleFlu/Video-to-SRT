"""Prepara clip di prova da FLEURS italiano (Google, CC-BY 4.0) per ``benchmark.py``.

Scarica solo l'inizio dell'archivio audio di test (fino a ``--mb`` MB, lettura in streaming),
unisce le frasi in clip da circa 2 minuti con 1 s di silenzio tra l'una e l'altra e scrive
per ogni clip il riferimento ``riferimenti/<clip>.srt`` con la trascrizione originale
(punteggiatura e maiuscole comprese). Clip lunghe come i video veri: il prompt iniziale di
Whisper agisce solo sui primi 30 s, frasi isolate ne esagererebbero l'effetto.

Con ``--lingua`` si scelgono le frasi in un'altra lingua (es. ``en_us``); con
``--traduzione it_it`` si scrive anche ``riferimenti_it/<clip>.txt``, la traduzione
italiana di ogni frase nell'ordine dell'audio (FLEURS ha le stesse frasi in tutte le lingue,
abbinate per id): serve a ``traduzione_prova.py``.

Uso (dalla root):
    .venv/bin/python -I tools/prepara_fleurs.py ~/Downloads/fleurs_it/clip --mb 50
    .venv/bin/python -I tools/prepara_fleurs.py ~/Downloads/fleurs_en/clip --lingua en_us \
        --traduzione it_it --mb 50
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
from typing import Dict, Iterable, Tuple

import numpy as np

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


def base(lang: str) -> str:
    """Cartella FLEURS di una lingua (es. ``it_it``, ``en_us``)."""
    return f"https://huggingface.co/datasets/google/fleurs/resolve/main/data/{lang}/"


def read_tsv(lang: str) -> list:
    """Righe di ``test.tsv`` di una lingua: id, file, testo originale, …"""
    with fetch(base(lang) + "test.tsv") as r:
        return list(csv.reader(r.read().decode("utf-8").splitlines(), delimiter="\t",
                               quoting=csv.QUOTE_NONE))


def parallel_text(source_rows: Iterable[list],
                  target_rows: Iterable[list]) -> Dict[str, Tuple[str, str]]:
    """File audio → (frase nella lingua del video, la stessa frase tradotta), abbinate per
    id FLEURS (colonna 0). Le frasi senza traduzione si scartano."""
    target = {row[0]: row[2] for row in target_rows if len(row) > 2}
    return {row[1]: (row[2], target[row[0]])
            for row in source_rows if len(row) > 2 and row[0] in target}


def fetch(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "bench"}))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("uscita", type=Path)
    ap.add_argument("--mb", type=float, default=50, help="massimo da scaricare dell'audio")
    ap.add_argument("--clip-s", type=float, default=120, help="durata indicativa di una clip")
    ap.add_argument("--lingua", default="it_it", help="lingua dell'audio (cartella FLEURS)")
    ap.add_argument("--traduzione", help="lingua del riferimento tradotto (es. it_it)")
    args = ap.parse_args()
    out = args.uscita.expanduser()
    (out / "riferimenti").mkdir(parents=True, exist_ok=True)

    rows = read_tsv(args.lingua)
    if args.traduzione:
        pairs = parallel_text(rows, read_tsv(args.traduzione))
        text = {name: src for name, (src, _tgt) in pairs.items()}
        translated = {name: tgt for name, (_src, tgt) in pairs.items()}
        trans_dir = out / f"riferimenti_{args.traduzione[:2]}"
        trans_dir.mkdir(parents=True, exist_ok=True)
    else:
        text = {row[1]: row[2] for row in rows if len(row) > 2}
        translated = {}

    sentences = []
    with fetch(base(args.lingua) + "audio/test.tar.gz") as r:
        stream = _Capped(r, int(args.mb * 1024 * 1024))
        try:
            with tarfile.open(fileobj=stream, mode="r|gz") as tar:
                for m in tar:
                    name = m.name.rsplit("/", 1)[-1]
                    if m.isfile() and name in text:
                        sentences.append((read_float_wav(tar.extractfile(m).read()),
                                          text[name], translated.get(name, "")))
        except (tarfile.ReadError, EOFError, ValueError) as e:
            if not sentences:
                raise
            print(f"download fermato al limite ({type(e).__name__})", file=sys.stderr)

    gap = np.zeros(int(GAP_S * RATE), dtype=np.float32)
    clips, cur = [], []
    for sentence in sentences:
        cur.append(sentence)
        if sum(len(s[0]) for s in cur) / RATE + GAP_S * len(cur) >= args.clip_s:
            clips.append(cur)
            cur = []
    if cur:
        clips.append(cur)

    total_words = 0
    for i, clip in enumerate(clips, 1):
        name = f"fleurs_{i:02d}"
        parts, srt, t = [gap], [], GAP_S
        for n, (audio, raw, _tgt) in enumerate(clip, 1):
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
        if args.traduzione:
            (trans_dir / f"{name}.txt").write_text(
                "".join(f"{tgt}\n" for _a, _r, tgt in clip), encoding="utf-8")
    secs = sum(len(s[0]) for s in sentences) / RATE
    print(f"{len(sentences)} frasi, {len(clips)} clip, {secs / 60:.1f} min di parlato, "
          f"{total_words} parole → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
