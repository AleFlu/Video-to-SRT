"""
word_timing.py — Tempi delle singole parole di un sottotitolo.

La trascrizione salva in ``Subtitle.words`` le parole di Whisper con i loro tempi. Il testo
però cambia dopo (tipografia, correzioni, modifiche a mano) e anche i tempi del sottotitolo
(trascinamento, tasti I/O, spostamento in un'altra pausa). ``word_spans`` riallinea ogni
volta le parole salvate al testo e ai tempi attuali, senza stato da tenere aggiornato:

- una parola del testo che corrisponde a una parola salvata ne prende i tempi;
- le parole nuove o cambiate dividono il tempo libero intorno in proporzione ai caratteri;
- se il sottotitolo è stato spostato (le parole salvate cadono per lo più fuori dai suoi
  tempi) le parole si spostano con lui;
- senza parole salvate (sottotitoli importati o nuovi) il tempo si divide in proporzione.

Il risultato sta sempre dentro ``start``–``end`` del sottotitolo, in ordine.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import List, Optional, Sequence, Tuple

from core.subtitle_layout import fold_word
from core.subtitle_model import Subtitle, WordTiming

_NON_WORD = re.compile(r"[^\w]+")


def _key(token: str) -> str:
    """Forma di confronto: minuscola, senza accenti né punteggiatura."""
    return _NON_WORD.sub("", fold_word(token))


def _resolved(sub: Subtitle) -> List[WordTiming]:
    """Parole salvate, spostate insieme al sottotitolo se è stato spostato."""
    words = [w for w in sub.words if w[1] >= w[0]]
    if not words:
        return []
    first, last = words[0][0], max(w[1] for w in words)
    span = max(last - first, 1e-6)
    overlap = min(last, sub.end) - max(first, sub.start)
    if overlap < 0.5 * span:
        shift = sub.start - first
        words = [(a + shift, b + shift, t) for a, b, t in words]
    return words


def _fill(spans: List[Optional[Tuple[float, float]]], tokens: Sequence[str],
          start: float, end: float) -> None:
    """Dà un tempo alle parole senza corrispondenza: il tratto libero tra la parola nota
    precedente e la successiva, diviso in proporzione ai caratteri."""
    n = len(tokens)
    i = 0
    while i < n:
        if spans[i] is not None:
            i += 1
            continue
        j = i
        while j < n and spans[j] is None:
            j += 1
        lo = spans[i - 1][1] if i > 0 else start
        hi = spans[j][0] if j < n else end
        if hi < lo:
            hi = lo
        total = sum(len(t) + 1 for t in tokens[i:j]) or 1
        pos = lo
        for k in range(i, j):
            step = (hi - lo) * (len(tokens[k]) + 1) / total
            spans[k] = (pos, pos + step)
            pos += step
        i = j


def word_spans(sub: Subtitle) -> List[WordTiming]:
    """Parole del testo attuale di ``sub`` con i loro tempi (vedi il docstring del modulo)."""
    tokens = sub.text.split()
    if not tokens:
        return []
    words = _resolved(sub)
    spans: List[Optional[Tuple[float, float]]] = [None] * len(tokens)
    if words:
        if len(words) == len(tokens):
            spans = [(a, b) for a, b, _t in words]
        else:
            matcher = SequenceMatcher(None, [_key(w[2]) for w in words],
                                      [_key(t) for t in tokens], autojunk=False)
            for block in matcher.get_matching_blocks():
                for k in range(block.size):
                    a, b, _t = words[block.a + k]
                    spans[block.b + k] = (a, b)
    _fill(spans, tokens, sub.start, sub.end)

    out: List[WordTiming] = []
    prev_end = sub.start
    for (a, b), tok in zip(spans, tokens):
        a = min(max(a, prev_end, sub.start), sub.end)
        b = min(max(b, a), sub.end)
        out.append((round(a, 3), round(b, 3), tok))
        prev_end = a
    return out


def active_word(spans: Sequence[WordTiming], t: float) -> int:
    """Indice della parola che si sta dicendo al tempo ``t``: l'ultima già cominciata
    (nelle pause resta evidenziata la precedente); -1 prima della prima."""
    idx = -1
    for i, (a, _b, _t) in enumerate(spans):
        if a <= t:
            idx = i
        else:
            break
    return idx
