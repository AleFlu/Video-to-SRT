"""
translate_project.py — Traduzione dei sottotitoli di un progetto, indipendente dalla UI.

- **Film**: un sottotitolo alla volta, con il suo limite di caratteri; tempi invariati. Una
  frase spezzata su più sottotitoli si traduce intera (con la somma dei limiti) e torna
  negli stessi sottotitoli (``core.translation_reflow.split_like``).
- **Reel e Dinamico**: i sottotitoli si raggruppano in frasi (``core.translation_reflow``),
  la frase si traduce intera con la somma dei limiti e si ridivide nei suoi tempi.

Si traduce sempre dal testo originale (``source_text``, se il progetto è già tradotto).
Le unità già in cache non vanno al modello e ogni blocco tradotto va in cache subito: dopo
un crash o un annullamento si riprende da dove si era arrivati.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import replace
from typing import Callable, List, Optional, Sequence, Tuple

from core.subtitle_layout import is_dialogue, light_punctuation
from core.subtitle_model import Subtitle, translated
from core.transcription_config import FORMAT_PRESETS, SOCIAL_FORMATS, ReadabilityLimits
from core.translation import PROMPT_VERSION, char_budget, translate_cues
from core.translation_cache import TranslationCache
from core.translation_reflow import group_sentences, reflow, split_like
from core.translator import Translator, TranslationStopped

logger = logging.getLogger(__name__)


class TranslationCancelled(Exception):
    """L'utente ha annullato la traduzione (le parti fatte restano in cache)."""


# Il modello che rifiuta invece di tradurre ("I can't translate this content"): l'inizio
# di una scusa o di un rifiuto e, nella stessa riga, di cosa parla (tradurre, contenuto,
# richiesta, aiuto). Solo l'inizio non basta: "Mi dispiace." e "Non posso aiutarti." sono
# battute normali
_REFUSAL = re.compile(
    r"^\W*(?:i'?m sorry|sorry|i (?:can(?:no|')?t|cannot|am unable to|won'?t)|as an ai|"
    r"mi dispiace|purtroppo|non posso|non sono in grado)\b.*?"
    r"\b(?:translat\w*|tradu\w*|content\w*|contenut\w*|request|richiest\w*|"
    r"assist\w*|help with|provide|fornire|language model|modello linguistico)\b",
    re.IGNORECASE)


def is_unusable(line: str) -> bool:
    """True se la riga tradotta non è una traduzione: vuota o un rifiuto del modello."""
    return not line.strip() or _REFUSAL.search(line) is not None


def cache_context(source_lang: str, glossary: Sequence[str]) -> str:
    """Quello che, oltre al testo e al limite, cambia la traduzione: la cache la usa nella
    chiave, così un glossario nuovo o un'altra lingua d'origine non ripescano righe vecchie."""
    terms = ",".join(sorted(t.strip().lower() for t in glossary if t.strip()))
    return f"v{PROMPT_VERSION}|{source_lang}|{terms}"


def _source(sub: Subtitle) -> str:
    return sub.source_text or sub.text


def _film_groups(subs: Sequence[Subtitle]) -> List[Tuple[int, int]]:
    """Film: i sottotitoli completi da soli, le frasi spezzate su più sottotitoli insieme
    (``group_sentences`` sull'originale). Un dialogo ("- a\\n- b") o un sottotitolo vuoto
    resta sempre da solo."""
    views = [replace(s, text=_source(s)) for s in subs]
    groups: List[Tuple[int, int]] = []
    for i, j in group_sentences(views):
        if j - i > 1 and any(is_dialogue(v.text) or not v.text.strip()
                             for v in views[i:j]):
            groups.extend((k, k + 1) for k in range(i, j))
        else:
            groups.append((i, j))
    return groups


def _units(subs: Sequence[Subtitle], fmt: str, limits: ReadabilityLimits
           ) -> List[Tuple[int, int, str, int]]:
    """Le unità da tradurre: ``(i, j, testo, limite)`` sui sottotitoli ``subs[i:j]``."""
    if fmt not in SOCIAL_FORMATS:
        return [(i, j, " ".join(" ".join(_source(s).split()) for s in subs[i:j])
                 if j - i > 1 else _source(subs[i]),
                 sum(char_budget(s.duration, limits) for s in subs[i:j]))
                for i, j in _film_groups(subs)]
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
    ogni riga tradotta. ``cancel_event`` si controlla tra un blocco e l'altro e ferma
    anche la risposta in corso (``Translator.stop_when``): TranslationCancelled, e il
    blocco interrotto non va in cache."""
    fmt = subtitle_format if subtitle_format in FORMAT_PRESETS else "film"
    limits = ReadabilityLimits().with_format(fmt)
    units = _units(subs, fmt, limits)
    total = len(units)
    results: List[Optional[str]] = [None] * total
    context = cache_context(source_lang, glossary)
    todo: List[int] = []
    for k, (_, _, text, budget) in enumerate(units):
        if not text.strip():
            results[k] = ""
            continue
        hit = cache.get(text, budget, context) if cache is not None else None
        if hit is not None and not is_unusable(hit):
            results[k] = hit
        else:
            todo.append(k)
    done = total - len(todo)
    if on_progress:
        on_progress(done, total)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise TranslationCancelled()

    # Interrompi ferma anche la risposta in corso, non solo fra un blocco e l'altro
    translator.stop_when(cancel_event.is_set if cancel_event is not None else None)

    def complete(prompt: str) -> str:
        try:
            return translator.complete(prompt)
        except TranslationStopped:
            raise TranslationCancelled() from None

    def translate(indices: List[int], count: bool) -> None:
        """Traduce le unità ``indices``; le righe vuote o rifiutate restano None e non
        vanno in cache. ``count``: fanno avanzare la percentuale (solo il primo giro)."""
        nonlocal done

        def on_lines(first: int, lines: List[str]) -> None:
            nonlocal done
            good = []
            for pos, line in enumerate(lines, first):
                k = indices[pos]
                if is_unusable(line):
                    continue
                results[k] = line
                good.append((units[k][2], units[k][3], line))
                if on_text:
                    on_text(line)
            if cache is not None and good:
                cache.put_many(good, context)
            if count:
                done += len(lines)
                if on_progress:
                    on_progress(done, total)
            check_cancel()

        _, stats = translate_cues([units[k][2] for k in indices],
                                  [units[k][3] for k in indices], complete,
                                  source_lang=source_lang, target_lang=target_lang,
                                  glossary=glossary, on_lines=on_lines)
        logger.info("Traduzione: %d unità, %s", len(indices), stats)

    check_cancel()
    if todo:
        translate(todo, True)
        # Le righe vuote o rifiutate si chiedono una seconda volta, da sole; se non vanno
        # ancora resta l'originale: meglio una riga da tradurre a mano di una vuota
        again = [k for k in todo if results[k] is None]
        if again:
            translate(again, False)
        missing = [k for k in again if results[k] is None]
        if missing:
            logger.warning("Traduzione: %d righe lasciate nella lingua originale", len(missing))
        for k in missing:
            results[k] = units[k][2]

    out: List[Subtitle] = []
    rules = limits.layout_rules()
    for (i, j, _, _), text in zip(units, results):
        text = text or ""
        if fmt not in SOCIAL_FORMATS:
            if j - i == 1:
                out.append(translated(subs[i], text))
                continue
            # frase spezzata: torna negli stessi sottotitoli, ognuno coi suoi tempi e il
            # suo originale; con meno parole che sottotitoli si ridivide come nei reel
            pieces_text = split_like([_source(s) for s in subs[i:j]], text)
            if pieces_text is not None:
                out.extend(translated(s, t) for s, t in zip(subs[i:j], pieces_text))
                continue
            pieces = reflow(subs[i:j], text, rules) if text.strip() else []
            out.extend(pieces or [translated(s, "") for s in subs[i:j]])
            continue
        pieces = reflow(subs[i:j], light_punctuation(text), rules) if text.strip() else []
        if not pieces:                       # frase vuota: i sottotitoli restano, vuoti
            pieces = [translated(s, "") for s in subs[i:j]]
        out.extend(replace(p, text=light_punctuation(p.text)) for p in pieces)
    return out
