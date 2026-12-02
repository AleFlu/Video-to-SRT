"""
translate_project.py — Traduzione dei sottotitoli di un progetto, indipendente dalla UI.

- **Film**: un sottotitolo alla volta, con il suo limite di caratteri; tempi invariati.
- **Reel e Dinamico**: i sottotitoli si raggruppano in frasi (``core.translation_reflow``),
  la frase si traduce intera con la somma dei limiti e si ridivide nei suoi tempi.

Si traduce sempre dal testo originale (``source_text``, se il progetto è già tradotto).
Le unità già in cache non vanno al modello e ogni blocco tradotto va in cache subito: dopo
un crash o un annullamento si riprende da dove si era arrivati.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from typing import Callable, List, Optional, Sequence, Tuple

from core.subtitle_layout import light_punctuation
from core.subtitle_model import Subtitle, translated
from core.transcription_config import FORMAT_PRESETS, SOCIAL_FORMATS, ReadabilityLimits
from core.translation import char_budget, translate_cues
from core.translation_cache import TranslationCache
from core.translation_reflow import group_sentences, reflow
from core.translator import Translator

logger = logging.getLogger(__name__)


class TranslationCancelled(Exception):
    """L'utente ha annullato la traduzione (le parti fatte restano in cache)."""


def _source(sub: Subtitle) -> str:
    return sub.source_text or sub.text


def _units(subs: Sequence[Subtitle], fmt: str, limits: ReadabilityLimits
           ) -> List[Tuple[int, int, str, int]]:
    """Le unità da tradurre: ``(i, j, testo, limite)`` sui sottotitoli ``subs[i:j]``."""
    if fmt not in SOCIAL_FORMATS:
        return [(i, i + 1, _source(s), char_budget(s.duration, limits))
                for i, s in enumerate(subs)]
    # Nei reel si raggruppa sull'originale; un progetto già tradotto ha più pezzi con lo
    # stesso originale: si prende una volta sola
    views = [replace(s, text=_source(s)) for s in subs]
    units = []
    for i, j in group_sentences(views):
        texts: List[str] = []
        for v in views[i:j]:
            if not texts or texts[-1] != v.text:
                texts.append(v.text)
        text = " ".join(" ".join(t.split()) for t in texts)
        units.append((i, j, text, sum(char_budget(s.duration, limits) for s in subs[i:j])))
    return units


def translate_subtitles(subs: Sequence[Subtitle], translator: Translator, *,
                        subtitle_format: str, source_lang: str, target_lang: str,
                        cache: Optional[TranslationCache], glossary: Sequence[str] = (),
                        on_progress: Optional[Callable[[int, int], None]] = None,
                        on_text: Optional[Callable[[str], None]] = None,
                        cancel_event: Optional[threading.Event] = None) -> List[Subtitle]:
    """I sottotitoli tradotti (``core.subtitle_model.translated``). ``on_progress(fatte,
    totale)`` conta le unità (sottotitoli nei film, frasi nei reel), ``on_text`` riceve
    ogni riga tradotta. ``cancel_event`` si controlla tra un blocco e l'altro:
    TranslationCancelled."""
    fmt = subtitle_format if subtitle_format in FORMAT_PRESETS else "film"
    limits = ReadabilityLimits().with_format(fmt)
    units = _units(subs, fmt, limits)
    total = len(units)
    results: List[Optional[str]] = [None] * total
    todo: List[int] = []
    for k, (_, _, text, budget) in enumerate(units):
        if not text.strip():
            results[k] = ""
            continue
        hit = cache.get(text, budget) if cache is not None else None
        if hit is not None:
            results[k] = hit
        else:
            todo.append(k)
    done = total - len(todo)
    if on_progress:
        on_progress(done, total)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise TranslationCancelled()

    def on_lines(first: int, lines: List[str]) -> None:
        nonlocal done
        for pos, line in enumerate(lines, first):
            results[todo[pos]] = line
            if on_text:
                on_text(line)
        if cache is not None:
            cache.put_many((units[todo[pos]][2], units[todo[pos]][3], line)
                           for pos, line in enumerate(lines, first))
        done += len(lines)
        if on_progress:
            on_progress(done, total)
        check_cancel()

    check_cancel()
    if todo:
        _, stats = translate_cues([units[k][2] for k in todo], [units[k][3] for k in todo],
                                  translator.complete, source_lang=source_lang,
                                  target_lang=target_lang, glossary=glossary,
                                  on_lines=on_lines)
        logger.info("Traduzione: %d unità, %s", len(todo), stats)

    out: List[Subtitle] = []
    rules = limits.layout_rules()
    for (i, j, _, _), text in zip(units, results):
        text = text or ""
        if fmt not in SOCIAL_FORMATS:
            out.append(translated(subs[i], text))
            continue
        pieces = reflow(subs[i:j], light_punctuation(text), rules) if text.strip() else []
        if not pieces:                       # frase vuota: i sottotitoli restano, vuoti
            pieces = [translated(s, "") for s in subs[i:j]]
        out.extend(replace(p, text=light_punctuation(p.text)) for p in pieces)
    return out
