"""Prova dei modelli di traduzione (fase 0): qualità, righe giuste, lunghezza, velocità.

Per ogni clip di una cartella: trascrizione nella lingua del video con le impostazioni
dell'app (in cache in ``<cartella>/trascrizioni/``, così Whisper gira una volta sola),
poi traduzione dei sottotitoli con ``core.translation.translate_cues`` e un modello GGUF
su llama.cpp. Salva un JSON con le misure:

- ``chrf``: qualità rispetto al riferimento ``<cartella>/riferimenti_it/<clip>.txt``
  (``prepara_fleurs.py --traduzione it_it``); chrF di corpus come sacrebleu con le
  impostazioni predefinite (n-grammi di caratteri 1–6, spazi tolti, β = 2);
- blocchi con il numero di righe giusto al primo colpo, righe entro il limite di caratteri;
- velocità (sottotitoli al secondo) e memoria di picco del processo.

Con ``--srt`` scrive gli SRT tradotti in ``<cartella>/tradotti_<modello>/`` da guardare
nell'app; con ``--dinamico`` (insieme a ``--formato reel``) li rispezza in blocchi di 3
parole.

Uso (dalla root):
    .venv/bin/python tools/traduzione_prova.py <cartella> <modello.gguf> esito.json
    .venv/bin/python tools/traduzione_prova.py <cartella> <modello.gguf> reel.json \\
        --formato reel --dinamico --srt
    .venv/bin/python tools/traduzione_prova.py --riassunto a.json b.json
"""

from __future__ import annotations

import argparse
import gc
import json
import resource
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Dict, List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from core.translator import LlamaTranslator, gemma4_turn  # noqa: E402

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".mp3", ".wav", ".m4a"}
CHRF_ORDER = 6
CHRF_BETA = 2.0


def _ngrams(text: str, n: int) -> Counter:
    s = "".join(text.split())
    return Counter(s[i:i + n] for i in range(len(s) - n + 1))


def chrf(hyps: Sequence[str], refs: Sequence[str]) -> float:
    """chrF di corpus (0–100): conti degli n-grammi sommati su tutti i segmenti, poi media
    degli F-β per ordine (solo gli ordini presenti in ipotesi e riferimento)."""
    match = [0] * (CHRF_ORDER + 1)
    hyp_n = [0] * (CHRF_ORDER + 1)
    ref_n = [0] * (CHRF_ORDER + 1)
    for hyp, ref in zip(hyps, refs):
        for n in range(1, CHRF_ORDER + 1):
            h, r = _ngrams(hyp, n), _ngrams(ref, n)
            match[n] += sum((h & r).values())
            hyp_n[n] += sum(h.values())
            ref_n[n] += sum(r.values())
    b2 = CHRF_BETA ** 2
    scores = []
    for n in range(1, CHRF_ORDER + 1):
        if hyp_n[n] == 0 or ref_n[n] == 0:
            continue
        prec, rec = match[n] / hyp_n[n], match[n] / ref_n[n]
        denom = b2 * prec + rec
        scores.append((1 + b2) * prec * rec / denom if denom > 0 else 0.0)
    return 100.0 * sum(scores) / len(scores) if scores else 0.0


def gemma_turn(prompt: str) -> str:
    """Il prompt nel formato di conversazione di Gemma 3 (vale anche per TranslateGemma)."""
    return f"<start_of_turn>user\n{prompt}<end_of_turn>\n<start_of_turn>model\n"


def turn_for(model: Path) -> Callable[[str], str]:
    """Il formato dei turni giusto per il file del modello, dal nome."""
    return gemma4_turn if "gemma-4" in model.name.lower() else gemma_turn


def split_by_words(text: str, start: float, end: float,
                   max_words: int = 3) -> List[Tuple[float, float, str]]:
    """Rispezza un sottotitolo tradotto in blocchi di ``max_words`` parole (reel Dinamico),
    con i tempi delle parole stimati in proporzione ai caratteri."""
    from core.subtitle_model import Subtitle
    from core.word_timing import word_spans

    spans = word_spans(Subtitle(start, end, text))
    parts = []
    for i in range(0, len(spans), max_words):
        group = spans[i:i + max_words]
        parts.append((group[0][0], group[-1][1], " ".join(w[2] for w in group)))
    if parts:
        parts[0] = (start, *parts[0][1:])
        parts[-1] = (parts[-1][0], end, parts[-1][2])
    return parts


def score_clip(lines: Sequence[str], ref_path: Path) -> dict:
    """Misure di una clip: le righe tradotte e, se c'è il riferimento, il suo chrF."""
    entry: dict = {"lines": list(lines)}
    if ref_path.exists():
        ref = ref_path.read_text(encoding="utf-8").split()
        entry["chrf"] = round(chrf([" ".join(lines)], [" ".join(ref)]), 2)
        entry["ref"] = " ".join(ref)
    return entry


def transcribe_clip(clip: Path, fmt: str, lang: str, cache: Path) -> List[dict]:
    """Sottotitoli della clip nella lingua del video, dalla cache o da Whisper."""
    path = cache / f"{clip.stem}.{fmt}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    import engine
    from core.transcription_config import ReadabilityLimits, TranscriptionConfig

    config = TranscriptionConfig(readability=ReadabilityLimits().with_format(fmt),
                                 language=lang)
    subs = engine.transcribe(str(clip), model_size=config.model_size,
                             beam_size=config.beam_size, vad_filter=config.vad_filter,
                             denoise=config.denoise, language=lang, config=config)
    rows = [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in subs]
    cache.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return rows


def release_whisper() -> None:
    """Libera Whisper prima di caricare il traduttore: in 8 GB non stanno insieme."""
    try:
        import engine
    except ImportError:
        return
    engine._model_cache["model"] = None
    engine._model_cache["model_key"] = None
    gc.collect()


def load_model(path: Path) -> Callable[[str], str]:
    """Funzione ``complete(prompt) -> risposta`` su llama.cpp (GPU dove c'è). Gemma 4
    passa dal motore dell'app (``core.translator``); Gemma 3 e TranslateGemma da qui."""
    if turn_for(path) is gemma4_turn:
        return LlamaTranslator(path).complete
    from llama_cpp import Llama

    llm = Llama(model_path=str(path), n_gpu_layers=-1, n_ctx=4096, verbose=False)
    turn = turn_for(path)

    def complete(prompt: str) -> str:
        out = llm.create_completion(turn(prompt), temperature=0, max_tokens=1024)
        return out["choices"][0]["text"]

    return complete


def peak_rss_mb() -> float:
    # macOS: ru_maxrss è in byte (su Linux in KB)
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024, 1)


def write_srt(rows: Sequence[Tuple[float, float, str]], path: Path) -> None:
    from core.srt_io import write_srt as _write
    from core.subtitle_model import Subtitle

    path.parent.mkdir(parents=True, exist_ok=True)
    _write([Subtitle(a, b, t) for a, b, t in rows], str(path))


def run(folder: Path, model: Path, blocco: int, fmt: str, dinamico: bool, lang: str,
        srt: bool) -> dict:
    from core.transcription_config import ReadabilityLimits
    from core.translation import TranslationStats, char_budget, translate_cues

    clips = sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTS)
    cache = folder / "trascrizioni"
    whisper_loaded = not all((cache / f"{c.stem}.{fmt}.json").exists() for c in clips)
    templates = {c: transcribe_clip(c, fmt, lang, cache) for c in clips}
    release_whisper()

    t0 = time.perf_counter()
    complete = load_model(model)
    load_s = time.perf_counter() - t0

    limits = ReadabilityLimits().with_format(fmt)
    total = TranslationStats()
    result: Dict = {"model": model.stem, "blocco": blocco, "formato": fmt,
                    "dinamico": dinamico, "whisper_in_process": whisper_loaded,
                    "load_s": round(load_s, 1), "clips": {}}
    secs = 0.0
    hyps, refs = [], []
    for clip, rows in templates.items():
        texts = [r["text"] for r in rows]
        budgets = [char_budget(r["end"] - r["start"], limits) for r in rows]
        t = time.perf_counter()
        lines, stats = translate_cues(texts, budgets, complete, source_lang=lang,
                                      target_lang="it", block_size=blocco)
        dt = time.perf_counter() - t
        secs += dt
        for k, v in asdict(stats).items():
            setattr(total, k, getattr(total, k) + v)
        entry = score_clip(lines, folder / "riferimenti_it" / f"{clip.stem}.txt")
        entry.update(secs=round(dt, 1), cues=len(rows), stats=asdict(stats),
                     source=texts, budgets=budgets)
        if "chrf" in entry:
            hyps.append(" ".join(lines))
            refs.append(entry["ref"])
        result["clips"][clip.name] = entry
        if srt:
            out_rows: List[Tuple[float, float, str]] = []
            for r, line in zip(rows, lines):
                if dinamico:
                    out_rows += split_by_words(line, r["start"], r["end"])
                else:
                    out_rows.append((r["start"], r["end"], line))
            suffix = "dinamico" if dinamico else fmt
            write_srt(out_rows, folder / f"tradotti_{model.stem}" / f"{clip.stem}.{suffix}.srt")
        extra = f"  chrF {entry['chrf']:.1f}" if "chrf" in entry else ""
        print(f"{dt:7.1f} s  {len(rows):3d} sottotitoli  {clip.name}{extra}", flush=True)

    cues = sum(c["cues"] for c in result["clips"].values())
    result.update(cues=cues, secs=round(secs, 1),
                  cues_per_s=round(cues / secs, 2) if secs else 0.0,
                  peak_rss_mb=peak_rss_mb(), stats=asdict(total))
    if hyps:
        result["chrf"] = round(chrf(hyps, refs), 2)
    return result


def summary(paths: Sequence[Path]) -> None:
    head = (f"{'file':28} {'modello':34} {'blocco':>6} {'formato':>8} {'chrF':>6} "
            f"{'ok1%':>5} {'entro%':>6} {'sub/s':>6} {'RSS MB':>7}")
    print(head)
    for p in paths:
        r = json.loads(p.read_text(encoding="utf-8"))
        s = r["stats"]
        ok1 = 100 * s["blocks_ok_first"] / s["blocks"] if s["blocks"] else 0
        within = 100 * (1 - s["over_budget"] / r["cues"]) if r["cues"] else 0
        fmt = "dinamico" if r.get("dinamico") else r["formato"]
        print(f"{p.name:28} {r['model'][:34]:34} {r['blocco']:>6} {fmt:>8} "
              f"{r.get('chrf', float('nan')):>6.1f} {ok1:>5.0f} {within:>6.0f} "
              f"{r['cues_per_s']:>6.2f} {r['peak_rss_mb']:>7.0f}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cartella", type=Path, nargs="?")
    ap.add_argument("modello", type=Path, nargs="?", help="file .gguf")
    ap.add_argument("uscita", type=Path, nargs="?")
    ap.add_argument("--blocco", type=int, default=25)
    ap.add_argument("--formato", choices=("film", "reel"), default="film")
    ap.add_argument("--dinamico", action="store_true", help="con reel: blocchi di 3 parole")
    ap.add_argument("--lingua", default="en", help="lingua del video")
    ap.add_argument("--srt", action="store_true", help="scrive gli SRT tradotti")
    ap.add_argument("--riassunto", type=Path, nargs="+", help="JSON da mettere a confronto")
    args = ap.parse_args()
    if args.riassunto:
        summary(args.riassunto)
        return 0
    if not (args.cartella and args.modello and args.uscita):
        ap.error("servono cartella, modello e file di uscita")
    result = run(args.cartella.expanduser(), args.modello.expanduser(), args.blocco,
                 args.formato, args.dinamico, args.lingua, args.srt)
    args.uscita.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"chrF {result.get('chrf', '—')}  {result['cues_per_s']} sottotitoli/s  "
          f"memoria di picco {result['peak_rss_mb']} MB → {args.uscita}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
