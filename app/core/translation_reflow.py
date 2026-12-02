"""
translation_reflow.py — Reel e Dinamico tradotti: frasi intere, ridivise nei loro tempi.

Nei reel i sottotitoli sono pezzi di frase (una riga, 2–3 parole nel Dinamico) e la
traduzione pezzo per pezzo non regge l'ordine delle parole di un'altra lingua. Si
raggruppano quindi i sottotitoli consecutivi in frasi (``group_sentences``), si traduce la
frase intera e la si ridivide con le regole di impaginazione dentro l'intervallo della
frase (``reflow``). I tempi delle parole tradotte non si conoscono: si stimano in
proporzione ai caratteri.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import List, Sequence, Tuple

from core.subtitle_layout import LayoutRules, Word, segment, time_subtitles, wrap_lines
from core.subtitle_model import Subtitle, translated

MAX_SENTENCE_CUES = 6
MAX_SENTENCE_CHARS = 200
SENTENCE_PAUSE_S = 0.7

# Fine frase: . ! ? … anche seguiti da virgolette o parentesi di chiusura
_SENTENCE_END = re.compile(r"[.!?…][\"'”»)\]]*\s*$")


def _flat(text: str) -> str:
    return " ".join(text.split())


def group_sentences(subs: Sequence[Subtitle]) -> List[Tuple[int, int]]:
    """Intervalli ``[i, j)`` di sottotitoli consecutivi che formano una frase. Un gruppo
    si chiude a fine frase, su una pausa oltre ``SENTENCE_PAUSE_S``, quando cambia chi
    parla o a ``MAX_SENTENCE_CUES`` sottotitoli / ``MAX_SENTENCE_CHARS`` caratteri."""
    groups: List[Tuple[int, int]] = []
    start = 0
    chars = 0
    for i, sub in enumerate(subs):
        length = len(_flat(sub.text))
        if i > start and chars + 1 + length > MAX_SENTENCE_CHARS:
            groups.append((start, i))
            start, chars = i, 0
        chars += length + (1 if i > start else 0)
        nxt = subs[i + 1] if i + 1 < len(subs) else None
        close = (nxt is None
                 or bool(_SENTENCE_END.search(sub.text))
                 or nxt.start - sub.end > SENTENCE_PAUSE_S
                 or nxt.speakers != sub.speakers
                 or i + 1 - start >= MAX_SENTENCE_CUES)
        if close:
            groups.append((start, i + 1))
            start, chars = i + 1, 0
    return groups


def _synthetic_words(text: str, start: float, end: float) -> List[Word]:
    """Le parole del testo con tempi in proporzione ai caratteri (spazi compresi)."""
    tokens = text.split()
    total = max(1, len(" ".join(tokens)))
    span = max(0.0, end - start)
    words: List[Word] = []
    pos = 0
    for tok in tokens:
        a = start + span * pos / total
        b = start + span * (pos + len(tok)) / total
        words.append(Word(" " + tok, a, b))
        pos += len(tok) + 1
    return words


def _whole_sentence(sources: Sequence[Subtitle]) -> Subtitle:
    """L'originale dell'intera frase (testo, parole, incerte), come un sottotitolo non
    tradotto. Pezzi consecutivi con lo stesso originale (frase già tradotta) contano una
    volta sola."""
    texts: List[str] = []
    words: list = []
    uncertain: list = []
    for s in sources:
        text = s.source_text or s.text
        if texts and texts[-1] == " ".join(text.split()):
            continue
        texts.append(" ".join(text.split()))
        words.extend(s.source_words or s.words)
        uncertain.extend(s.source_uncertain or s.uncertain)
    return replace(sources[0], text=" ".join(texts), words=tuple(words),
                   uncertain=tuple(uncertain), source_text="", source_words=(),
                   source_uncertain=())


def reflow(sources: Sequence[Subtitle], text: str, rules: LayoutRules) -> List[Subtitle]:
    """Il testo tradotto di una frase ridiviso in sottotitoli dentro l'intervallo dei suoi
    originali ``sources``. Ognuno porta l'originale della frase intera (così "Mostra
    originale" e una nuova traduzione non perdono nulla), le voci del primo e nessuna
    parola con i tempi."""
    t0, t1 = sources[0].start, sources[-1].end
    whole = _whole_sentence(sources)
    words = _synthetic_words(text, t0, t1)
    if not words:
        return []
    pieces = time_subtitles(segment(words, set(), rules), rules, audio_end=t1)
    out: List[Subtitle] = []
    for k, piece in enumerate(pieces):
        a = t0 if k == 0 else max(t0, float(piece["start"]))
        b = min(t1, float(piece["end"]))
        if b <= a:
            b = min(t1, a + 0.001)
        sub = translated(whole, wrap_lines(str(piece["text"]), rules))
        out.append(replace(sub, start=a, end=b, speakers=sources[0].speakers))
    return out
