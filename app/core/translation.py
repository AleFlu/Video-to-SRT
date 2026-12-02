"""
translation.py — Traduzione dei sottotitoli a blocchi, indipendente dal modello.

Design in ``docs/superpowers/specs/2026-12-01-traduzione-design.md``. I tempi vengono dai
sottotitoli nella lingua originale e non cambiano mai: ogni sottotitolo tradotto eredita
inizio e fine del suo originale. Qui c'è solo la parte che non dipende dal motore:

- il limite di caratteri di ogni sottotitolo (``char_budget``);
- il prompt con le righe numerate e quello per accorciare una riga;
- la lettura della risposta (``parse_numbered``): valida solo con i numeri 1..N esatti;
- il ciclo a blocchi (``translate_cues``): se il numero di righe non torna il blocco si
  dimezza; le righe troppo lunghe si richiedono una volta, più corte.

Il motore è una funzione ``complete(prompt) -> risposta``: llama.cpp nell'app, una
funzione finta nei test. Il prompt è in inglese, perché Gemma segue meglio le istruzioni
in inglese.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from core.transcription_config import ReadabilityLimits

LANGUAGE_NAMES: Dict[str, str] = {
    "en": "English", "it": "Italian", "es": "Spanish", "fr": "French", "de": "German",
}

# Righe già tradotte passate come contesto a ogni blocco
CONTEXT_LINES = 10

_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s*(?:\[max \d+\]\s*)?(.*?)\s*$")
_LEADING_NUMBER = re.compile(r"^\s*(?:\d+[.)]\s*)?(?:\[max \d+\]\s*)?")
_LABEL = re.compile(r"^(?:shortened\s+)?subtitle\s*:\s*", re.IGNORECASE)


@dataclass
class TranslationStats:
    """Conti di una traduzione, per le misure della prova e per il log."""
    blocks: int = 0               # blocchi richiesti (prima di eventuali dimezzamenti)
    blocks_ok_first: int = 0      # blocchi con il numero di righe giusto al primo colpo
    splits: int = 0               # dimezzamenti per numero di righe sbagliato
    condense_requests: int = 0    # righe richieste di nuovo, più corte
    over_budget: int = 0          # righe rimaste più lunghe del limite


def _name(code: str) -> str:
    return LANGUAGE_NAMES.get(code, code)


def _flat(text: str) -> str:
    """Una riga sola: gli a capo (dialoghi, righe del sottotitolo) diventano spazi."""
    return " ".join(text.split())


def char_budget(duration: float, limits: ReadabilityLimits) -> int:
    """Caratteri al massimo per un sottotitolo di ``duration`` secondi: il più stretto tra
    lo spazio del formato (righe × caratteri per riga) e la velocità di lettura massima."""
    space = limits.max_lines * limits.max_chars_per_line
    reading = math.floor(max(0.0, duration) * limits.max_cps)
    return max(1, min(space, reading))


def build_prompt(lines: Sequence[str], budgets: Sequence[int], source_lang: str,
                 target_lang: str, context: Sequence[str] = (),
                 glossary: Sequence[str] = ()) -> str:
    """Prompt per tradurre un blocco di sottotitoli numerati, con il limite di ognuno."""
    n = len(lines)
    rules = [
        f"- Return exactly {n} lines, numbered 1 to {n}, one per subtitle, in the same order.",
        "- Never merge or split subtitles. If a sentence continues in the next subtitle, "
        "translate it so it continues there too.",
        "- Keep each line within the character limit shown in brackets; condense like a "
        "professional subtitler when needed.",
    ]
    if glossary:
        rules.append(f"- Keep these terms unchanged: {', '.join(glossary)}")
    rules.append("- Output only the numbered lines.")
    parts = [f"Translate these {n} numbered subtitles from {_name(source_lang)} to "
             f"{_name(target_lang)}.", "Rules:", *rules, ""]
    if context:
        parts += ["Previous subtitles, already translated (context only, do not output them):",
                  *(_flat(c) for c in context), ""]
    parts.append("Subtitles:")
    parts += [f"{i}. [max {b}] {_flat(t)}" for i, (t, b) in enumerate(zip(lines, budgets), 1)]
    return "\n".join(parts)


def build_condense_prompt(source: str, translation: str, budget: int, target_lang: str) -> str:
    """Prompt per accorciare una riga tradotta che supera il suo limite."""
    return "\n".join([
        f"Shorten this {_name(target_lang)} subtitle to at most {budget} characters, "
        "keeping the meaning of the original.",
        f"Original: {_flat(source)}",
        f"Subtitle: {_flat(translation)}",
        "Output only the shortened subtitle.",
    ])


def _entries(reply: str) -> List[Tuple[int, str]]:
    """Le righe numerate della risposta, in ordine, come (numero, testo). Una riga non
    numerata tra due numerate (dialogo, risposta andata a capo) si unisce a quella prima;
    quelle prima della prima numerata e dopo l'ultima (preamboli, saluti) si scartano.
    Un "[max N]" ripetuto dal modello si toglie."""
    entries: List[Tuple[int, str]] = []
    pending: List[str] = []
    for line in reply.splitlines():
        m = _NUMBERED.match(line)
        if m:
            if entries and pending:
                k, text = entries[-1]
                entries[-1] = (k, _flat(" ".join([text, *pending])))
            pending = []
            entries.append((int(m.group(1)), m.group(2)))
        elif line.strip():
            pending.append(line.strip())
    return entries


def parse_numbered(reply: str, n: int) -> Optional[List[str]]:
    """Le ``n`` righe tradotte di una risposta, in ordine, oppure None se i numeri non
    sono esattamente 1..n, ognuno una volta."""
    entries = _entries(reply)
    if sorted(k for k, _ in entries) != list(range(1, n + 1)):
        return None
    found = dict(entries)
    return [found[k] for k in range(1, n + 1)]


def _single_line(reply: str) -> str:
    """Ultima risorsa per un blocco da un solo sottotitolo con la numerazione sbagliata:
    la riga 1 se c'è, l'unica riga numerata se è una sola, altrimenti tutta la risposta
    su una riga, senza numero iniziale né "[max N]"."""
    entries = _entries(reply)
    found = dict(reversed(entries))           # a parità di numero vince la prima
    if 1 in found:
        return found[1]
    if len(entries) == 1:
        return entries[0][1]
    return _LEADING_NUMBER.sub("", _flat(reply))


def _condensed(reply: str) -> str:
    """Il sottotitolo accorciato dalla risposta: la prima riga che non è un preambolo
    (finisce con ":"), senza l'etichetta "Subtitle:" e senza virgolette intorno."""
    for line in reply.splitlines():
        line = line.strip()
        if not line or line.endswith(":"):
            continue
        line = _LABEL.sub("", line).strip().strip("\"'“”«»").strip()
        if line:
            return line
    return ""


def translate_cues(texts: Sequence[str], budgets: Sequence[int],
                   complete: Callable[[str], str], *, source_lang: str, target_lang: str,
                   block_size: int = 25, glossary: Sequence[str] = (),
                   on_block: Optional[Callable[[int, int], None]] = None,
                   ) -> Tuple[List[str], TranslationStats]:
    """Traduce ``texts`` a blocchi di ``block_size``: una riga tradotta per sottotitolo,
    nello stesso ordine. ``on_block(fatti, totale)`` dopo ogni blocco completato."""
    total = len(texts)
    out: List[str] = []
    stats = TranslationStats()

    def condense(i: int, line: str) -> str:
        if len(line) <= budgets[i]:
            return line
        stats.condense_requests += 1
        shorter = _condensed(complete(
            build_condense_prompt(texts[i], line, budgets[i], target_lang)))
        if shorter and len(shorter) < len(line):
            line = shorter
        if len(line) > budgets[i]:
            stats.over_budget += 1
        return line

    def run(lo: int, hi: int, first: bool) -> None:
        prompt = build_prompt(texts[lo:hi], budgets[lo:hi], source_lang, target_lang,
                              context=out[-CONTEXT_LINES:], glossary=glossary)
        reply = complete(prompt)
        lines = parse_numbered(reply, hi - lo)
        if lines is None and hi - lo > 1:
            stats.splits += 1
            mid = (lo + hi) // 2
            run(lo, mid, False)
            run(mid, hi, False)
            return
        if lines is None:
            lines = [_single_line(reply)]
        elif first:
            stats.blocks_ok_first += 1
        out.extend(condense(lo + k, line) for k, line in enumerate(lines))

    for lo in range(0, total, max(1, block_size)):
        hi = min(total, lo + max(1, block_size))
        stats.blocks += 1
        run(lo, hi, True)
        if on_block:
            on_block(len(out), total)
    return out, stats
