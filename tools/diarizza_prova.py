"""Prova del riconoscimento di chi parla (diarizzazione) su un video, da controllare a orecchio.

Stampa i turni (inizio, fine, voce) e, se c'è un JSON di ``benchmark.py`` con quella clip,
ogni sottotitolo con la voce che gli toccherebbe: così si legge "1: Bello fresco oggi, eh?"
e si verifica ascoltando.

Uso, dalla root (modelli in ``_build_speakers/``, vedi ``tools/scarica_modelli_voci.py``):
    .venv/bin/python tools/diarizza_prova.py "<video>" [--persone 2] [--json clip.json]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))


def main() -> int:
    from faster_whisper.audio import decode_audio

    from core.diarization import SAMPLE_RATE, diarize, speaker_at

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("video", type=Path)
    ap.add_argument("--persone", type=int, default=0, help="0 = stima automatica")
    ap.add_argument("--json", type=Path, help="risultato di benchmark.py con questa clip")
    ap.add_argument("--modelli", type=Path, default=ROOT / "_build_speakers")
    args = ap.parse_args()

    t0 = time.perf_counter()
    samples = decode_audio(str(args.video), sampling_rate=SAMPLE_RATE)
    t1 = time.perf_counter()
    turns = diarize(samples, num_speakers=args.persone or None, models_dir=str(args.modelli))
    t2 = time.perf_counter()
    secs = len(samples) / SAMPLE_RATE
    voices = sorted({t.speaker for t in turns})
    print(f"{args.video.name}: {secs:.0f} s di audio, {len(turns)} turni, voci {voices} "
          f"(decodifica {t1 - t0:.1f} s, diarizzazione {t2 - t1:.1f} s)")
    for t in turns:
        print(f"  {t.start:7.2f} – {t.end:7.2f}  voce {t.speaker}")
    if args.json:
        clips = json.loads(args.json.read_text(encoding="utf-8"))["clips"]
        subs = clips.get(args.video.name, {}).get("subs", [])
        print("\nSottotitoli con la voce:")
        for start, end, text in subs:
            print(f"  {start:7.2f}  {speaker_at(start, end, turns) or '?'}: {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
