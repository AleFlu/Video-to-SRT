"""Benchmark della trascrizione su clip corte: tempi, testo e (dove c'è) errore sulle parole.

Trascrive ogni video di una cartella con le impostazioni predefinite dell'app e salva un
JSON. Con ``--confronta`` lo paragona a un'esecuzione precedente: serve a controllare,
prima e dopo una modifica, che il testo resti identico e i tempi non peggiorino.

Riferimenti facoltativi in ``<cartella>/riferimenti/`` (vedi il LEGGIMI lì):
``<clip>.srt`` testo corretto a mano, ``<clip>.ignora.txt`` tratti "inizio-fine" da non
contare. Con un riferimento si calcola il WER (parole sbagliate, mancanti o in più sul
totale delle parole giuste).

Con un riferimento misura anche la punteggiatura (punti e punti di domanda, virgole: F1
sulle parole allineate) e le maiuscole sbagliate, e separa il WER dei primi 30 s (dove agisce
il prompt iniziale) da quello del resto. ``--prompt`` sceglie il prompt iniziale da provare;
``--riassunto`` mette a confronto più esecuzioni già salvate.

Uso, dalla cartella ``app``:
    ../.venv/bin/python ../tools/benchmark.py <cartella clip> prima.json
    ../.venv/bin/python ../tools/benchmark.py <cartella clip> dopo.json --confronta prima.json
    ../.venv/bin/python ../tools/benchmark.py <cartella clip> b.json --prompt istruzioni
    ../.venv/bin/python ../tools/benchmark.py --riassunto a.json b.json c.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".mp3", ".wav", ".m4a"}
PROMPT_WINDOW_S = 30.0

# Prompt italiano predefinito fino al 1/12/2026, scritto come istruzioni (``--prompt
# istruzioni``): resta qui per poterlo rimisurare contro quello attuale.
INSTRUCTION_PROMPT = (
    "Trascrizione fedele in italiano. Mantieni invariate le parole straniere "
    "pronunciate dallo speaker: termini tecnici inglesi, brand, comandi, anglicismi. "
    "Esempi: machine learning, deploy, framework, backend, feature, ok, trend, "
    "social media, iPhone, Google, npm, git. "
    "Punteggiatura italiana: punto, virgola, punto interrogativo, punto esclamativo, due punti. "
    "Apostrofi: c'è, dell', un'altra, l'uomo. Accenti: è, à, ì, ò, ù. "
    "Sì (affermazione). Nomi propri con maiuscola."
)


def words(text: str) -> list:
    """Parole minuscole senza punteggiatura (l'apostrofo separa: "l'altra" → l, altra)."""
    return re.findall(r"\w+", text.lower())


def edits(ref: list, hyp: list) -> int:
    """Distanza di modifica tra liste di parole (sostituite, mancanti, in più)."""
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1]


def wer(ref: list, hyp: list) -> float:
    """Distanza di modifica sul numero di parole del riferimento."""
    if not ref:
        return 0.0 if not hyp else 1.0
    return edits(ref, hyp) / len(ref)


def tokens(text: str) -> list:
    """Parole con la punteggiatura che le segue e la maiuscola: (parola, segno, maiuscola).

    Segno: "." (anche ! ; : …), "?" o "," — None se dopo la parola non c'è punteggiatura.
    """
    found = list(re.finditer(r"\w+", text))
    out = []
    for k, m in enumerate(found):
        gap = text[m.end():found[k + 1].start() if k + 1 < len(found) else len(text)]
        mark = None
        for ch in gap:
            if ch == "?":
                mark = "?"
            elif ch in ".!;:…":
                mark = "."
            elif ch == ",":
                mark = ","
            if mark:
                break
        out.append((m.group().lower(), mark, m.group()[0].isupper()))
    return out


def align(ref: list, hyp: list) -> list:
    """Coppie (i, j) di parole uguali nell'allineamento a distanza minima."""
    n, m = len(ref), len(hyp)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1,
                          d[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]))
    pairs, i, j = [], n, m
    while i > 0 and j > 0:
        if ref[i - 1] == hyp[j - 1] and d[i][j] == d[i - 1][j - 1]:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j - 1] + 1:
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def style_counts(ref_text: str, hyp_text: str) -> dict:
    """Punteggiatura e maiuscole sulle parole che riferimento e trascrizione hanno in comune.

    Per "punti" (. e ?, il ? deve essere un ?) e "virgole": [giusti, nel riferimento, nella
    trascrizione]; "maiuscole": [sbagliate, parole confrontate].
    """
    r, h = tokens(ref_text), tokens(hyp_text)
    out = {"punti": [0, 0, 0], "virgole": [0, 0, 0], "maiuscole": [0, 0]}
    for i, j in align([w for w, _, _ in r], [w for w, _, _ in h]):
        _, rm, rc = r[i]
        _, hm, hc = h[j]
        for key, marks in (("punti", (".", "?")), ("virgole", (",",))):
            c = out[key]
            c[0] += rm in marks and rm == hm
            c[1] += rm in marks
            c[2] += hm in marks
        out["maiuscole"][0] += rc != hc
        out["maiuscole"][1] += 1
    return out


def f1(c: list) -> float:
    """F1 da [giusti, nel riferimento, nella trascrizione]."""
    return 2 * c[0] / (c[1] + c[2]) if c[1] + c[2] else 1.0


def ignored_ranges(path: Path) -> list:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*([\d.]+)\s*-\s*([\d.]+)", line)
        if m:
            out.append((float(m.group(1)), float(m.group(2))))
    return out


def counted_subs(subs, ranges, lo: float = 0.0, hi: float = float("inf")) -> str:
    """Testo dei sottotitoli con il centro tra ``lo`` e ``hi`` e fuori dai tratti da ignorare."""
    kept = []
    for start, end, text in subs:
        mid = (start + end) / 2
        if lo <= mid < hi and not any(a <= mid <= b for a, b in ranges):
            kept.append(text)
    return " ".join(kept)


def counted_text(subs, ranges) -> list:
    """Parole dei sottotitoli il cui centro non cade in un tratto da ignorare."""
    return words(counted_subs(subs, ranges))


def prompt_window_end(good) -> float:
    """Fine della zona del prompt iniziale: dopo l'ultima frase del riferimento che comincia
    nei primi 30 s (taglio in una pausa, non a metà frase)."""
    ends = [e for s, e, _ in good if s < PROMPT_WINDOW_S]
    return max(ends) + 0.3 if ends else PROMPT_WINDOW_S


def reference_counts(good, rows, ranges) -> dict:
    """Conteggi grezzi rispetto al riferimento, sommabili tra clip."""
    cut = prompt_window_end(good)
    counts = {}
    for key, lo, hi in (("tutto", 0.0, float("inf")), ("inizio", 0.0, cut),
                        ("resto", cut, float("inf"))):
        ref = words(counted_subs(good, ranges, lo, hi))
        counts[key] = [edits(ref, words(counted_subs(rows, ranges, lo, hi))), len(ref)]
    counts.update(style_counts(counted_subs(good, ranges), counted_subs(rows, ranges)))
    return counts


def make_config(model: str, prompt: str, speakers: str = "off", language: str = "it"):
    """Configurazione predefinita dell'app con il prompt iniziale scelto per l'italiano,
    il riconoscimento di chi parla (``speakers``: "off", "auto", "2"…) e la lingua
    (``language``: "it", "auto" per il rilevamento…)."""
    from core.transcription_config import TranscriptionConfig

    config = TranscriptionConfig(model_size=model, speakers=speakers, language=language)
    if prompt == "attuale":
        return config
    prompts = () if prompt == "nessuno" else (("it", INSTRUCTION_PROMPT),)
    return replace(config, decoding=replace(config.decoding, initial_prompts=prompts))


def run(folder: Path, model: str, prompt: str = "attuale", speakers: str = "off",
        language: str = "it") -> dict:
    import engine
    from core.srt_io import parse_srt

    config = make_config(model, prompt, speakers, language)
    t0 = time.perf_counter()
    engine._get_or_load_model(model)
    result = {"model": model, "prompt": prompt, "speakers": speakers, "language": language,
              "load_s": round(time.perf_counter() - t0, 1), "clips": {}}
    refs = folder / "riferimenti"
    for clip in sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTS):
        t = time.perf_counter()
        subs = engine.transcribe(
            str(clip), model_size=model, beam_size=config.beam_size,
            vad_filter=config.vad_filter, denoise=config.denoise, language=config.language,
            config=config)
        secs = time.perf_counter() - t
        rows = [(s["start"], s["end"], s["text"]) for s in subs]
        voices = [list(s.get("speakers", ())) for s in subs]
        entry = {"secs": round(secs, 1), "n_subs": len(rows),
                 "subs": [[round(a, 3), round(b, 3), x] for a, b, x in rows]}
        if any(voices):
            entry["voci"] = voices
        ref = refs / f"{clip.stem}.srt"
        if ref.exists():
            ranges = ignored_ranges(refs / f"{clip.stem}.ignora.txt")
            good = [(s.start, s.end, s.text) for s in parse_srt(str(ref))]
            entry["wer"] = round(wer(counted_text(good, ranges), counted_text(rows, ranges)), 4)
            entry["conti"] = reference_counts(good, rows, ranges)
        result["clips"][clip.name] = entry
        extra = f"  WER {entry['wer']:.1%}" if "wer" in entry else ""
        print(f"{secs:7.1f} s  {len(rows):3d} sottotitoli  {clip.name}{extra}", flush=True)
    result["total_s"] = round(sum(c["secs"] for c in result["clips"].values()), 1)
    print(f"Totale {result['total_s']} s (caricamento modello {result['load_s']} s)")
    return result


def compare(before: dict, after: dict) -> bool:
    """Stampa il confronto; False se un testo è cambiato."""
    same_all = True
    print(f"\n{'clip':40s} {'prima':>8s} {'dopo':>8s} {'diff':>7s}  testo")
    for name, b in before["clips"].items():
        a = after["clips"].get(name)
        if a is None:
            print(f"{name:40s} mancante nell'esecuzione nuova")
            same_all = False
            continue
        same = b["subs"] == a["subs"]
        same_all &= same
        diff = (a["secs"] - b["secs"]) / b["secs"] if b["secs"] else 0.0
        note = "identico" if same else "CAMBIATO"
        if "wer" in a:
            note += f" (WER {b.get('wer', 0):.1%} → {a['wer']:.1%})"
        print(f"{name[:40]:40s} {b['secs']:7.1f}s {a['secs']:7.1f}s {diff:+7.1%}  {note}")
    tb, ta = before["total_s"], after["total_s"]
    print(f"{'Totale':40s} {tb:7.1f}s {ta:7.1f}s {(ta - tb) / tb:+7.1%}")
    return same_all


def totals(result: dict) -> dict:
    """Somma dei conteggi di tutte le clip con riferimento."""
    tot: dict = {}
    for clip in result["clips"].values():
        for key, vals in clip.get("conti", {}).items():
            tot[key] = [a + b for a, b in zip(tot.get(key, [0] * len(vals)), vals)]
    return tot


def summary(runs: list) -> None:
    """Tabella con una colonna per esecuzione: WER, zona del prompt, punteggiatura."""
    tots = [totals(r) for r in runs]
    rows = [("WER totale", lambda t: t["tutto"][0] / t["tutto"][1]),
            ("WER primi 30 s", lambda t: t["inizio"][0] / t["inizio"][1]),
            ("WER resto", lambda t: t["resto"][0] / t["resto"][1]),
            ("F1 punti e ?", lambda t: f1(t["punti"])),
            ("F1 virgole", lambda t: f1(t["virgole"])),
            ("maiuscole sbagliate", lambda t: t["maiuscole"][0] / t["maiuscole"][1])]
    print(f"{'':22s}" + "".join(f"{r.get('prompt', '?'):>12s}" for r in runs))
    for label, fn in rows:
        cells = []
        for t in tots:
            try:
                cells.append(f"{fn(t):12.1%}")
            except (KeyError, ZeroDivisionError):
                cells.append(f"{'—':>12s}")
        print(f"{label:22s}" + "".join(cells))
    print(f"{'parole nel riferimento':22s}"
          + "".join(f"{t.get('tutto', [0, 0])[1]:12d}" for t in tots))
    print(f"{'tempo totale':22s}" + "".join(f"{r['total_s']:11.0f}s" for r in runs))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cartella", type=Path, nargs="?")
    ap.add_argument("uscita", type=Path, nargs="?")
    ap.add_argument("--modello", default="large-v3")
    ap.add_argument("--prompt", choices=("attuale", "istruzioni", "nessuno"), default="attuale",
                    help="prompt iniziale italiano: quello dell'app, il vecchio a istruzioni, nessuno")
    ap.add_argument("--voci", default="off",
                    help="chi parla: off (predefinito), auto, oppure il numero di persone")
    ap.add_argument("--lingua", default="it",
                    help="lingua del video: it (predefinito), auto per il rilevamento, en…")
    ap.add_argument("--confronta", type=Path, help="JSON di un'esecuzione precedente")
    ap.add_argument("--riassunto", type=Path, nargs="+", help="JSON da mettere a confronto")
    args = ap.parse_args()
    if args.riassunto:
        summary([json.loads(p.read_text(encoding="utf-8")) for p in args.riassunto])
        return 0
    if not (args.cartella and args.uscita):
        ap.error("servono cartella e file di uscita (oppure --riassunto)")
    args.cartella, args.uscita = args.cartella.resolve(), args.uscita.resolve()
    if args.confronta:
        args.confronta = args.confronta.resolve()
    os.chdir(Path(__file__).resolve().parent.parent / "app")
    result = run(args.cartella, args.modello, args.prompt, args.voci, args.lingua)
    args.uscita.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.confronta:
        return 0 if compare(json.loads(args.confronta.read_text(encoding="utf-8")), result) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
