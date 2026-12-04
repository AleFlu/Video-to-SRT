"""
language_versions.py — Le lingue esportabili di un progetto tradotto.

- ``TRANSLATED``: i sottotitoli come sono (italiano).
- ``ORIGINAL``: la trascrizione nella lingua del video (``source_text``).
- ``BILINGUAL``: italiano sopra, originale sotto.

Nei reel e nel Dinamico la frase tradotta è ridivisa in pezzi che portano tutti l'originale
della frase intera (``core.translation_reflow``): pezzi consecutivi con lo stesso originale
diventano un sottotitolo solo, con i tempi di tutta la frase. Nei film ogni sottotitolo è
tradotto da solo e resta com'è. Un sottotitolo senza originale (aggiunto dopo la
traduzione) resta com'è in tutte le versioni.
"""

from __future__ import annotations

from dataclasses import replace
from typing import List, Sequence, Tuple

from core.subtitle_model import Subtitle
from core.transcription_config import SOCIAL_FORMATS

TRANSLATED = "tradotto"
ORIGINAL = "originale"
BILINGUAL = "bilingue"


def _norm(text: str) -> str:
    return " ".join(text.split())


def _groups(subs: Sequence[Subtitle], subtitle_format: str) -> List[Tuple[int, int]]:
    """Intervalli ``[i, j)`` di sottotitoli con lo stesso originale (solo reel e Dinamico)."""
    merge = subtitle_format in SOCIAL_FORMATS
    groups: List[Tuple[int, int]] = []
    i = 0
    while i < len(subs):
        j = i + 1
        key = _norm(subs[i].source_text)
        while merge and key and j < len(subs) and _norm(subs[j].source_text) == key:
            j += 1
        groups.append((i, j))
        i = j
    return groups


def _original(first: Subtitle, last: Subtitle) -> Subtitle:
    return replace(first, end=last.end, text=first.source_text, words=first.source_words,
                   uncertain=first.source_uncertain, asr_text=first.source_text,
                   source_text="", source_words=(), source_uncertain=())


def _bilingual(pieces: Sequence[Subtitle]) -> Subtitle:
    first = pieces[0]
    italian = " ".join(_norm(p.text) for p in pieces) if len(pieces) > 1 else first.text
    return replace(first, end=pieces[-1].end, text=f"{italian}\n{first.source_text}",
                   words=(), uncertain=(), asr_text="",
                   source_text="", source_words=(), source_uncertain=())


def language_version(subs: Sequence[Subtitle], which: str,
                     subtitle_format: str = "film") -> List[Subtitle]:
    """I sottotitoli ``subs`` nella versione ``which`` (``TRANSLATED``, ``ORIGINAL`` o
    ``BILINGUAL``)."""
    if which not in (ORIGINAL, BILINGUAL):
        return list(subs)
    out: List[Subtitle] = []
    for i, j in _groups(subs, subtitle_format):
        if not subs[i].source_text:
            out.extend(subs[i:j])
        elif which == ORIGINAL:
            out.append(_original(subs[i], subs[j - 1]))
        else:
            out.append(_bilingual(subs[i:j]))
    return out
