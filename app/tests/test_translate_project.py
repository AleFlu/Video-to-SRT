"""
test_translate_project.py — Traduzione di un progetto con un traduttore finto: film
sottotitolo per sottotitolo, reel a frasi intere, cache per riprendere, annullamento.
"""

from __future__ import annotations

import threading

import pytest

from core.subtitle_model import Subtitle, translated
from core.transcription_config import ReadabilityLimits
from core.translate_project import TranslationCancelled, translate_subtitles
from core.translation import char_budget
from core.translation_cache import TranslationCache
from core.translator import FakeTranslator


def echo(prompt):            # traduttore finto: "it:" davanti a ogni riga numerata
    out = []
    for line in prompt.split("Subtitles:\n", 1)[1].splitlines():
        n, rest = line.split(". ", 1)
        out.append(f"{n}. it:{rest.split('] ', 1)[1]}")
    return "\n".join(out)


def _run(subs, fmt="film", **kw):
    kw.setdefault("cache", None)
    return translate_subtitles(subs, kw.pop("translator", FakeTranslator(echo)),
                               subtitle_format=fmt, source_lang="en", target_lang="it", **kw)


def test_film_keeps_every_cue_and_its_times():
    subs = [Subtitle(0, 1, "Hi."), Subtitle(1.5, 3, "Bye.")]
    out = _run(subs)
    assert [(s.start, s.end, s.text, s.source_text) for s in out] == \
        [(0, 1, "it:Hi.", "Hi."), (1.5, 3, "it:Bye.", "Bye.")]


def test_resume_asks_only_missing_units(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    subs = [Subtitle(0, 1, "Hi."), Subtitle(1.5, 3, "Bye.")]
    cache.put_many([("Hi.", char_budget(1.0, ReadabilityLimits()), "Ciao.")])
    prompts = []
    fake = FakeTranslator(lambda p: (prompts.append(p), echo(p))[1])
    out = _run(subs, cache=cache, translator=fake)
    assert out[0].text == "Ciao." and out[1].text == "it:Bye."
    assert len(prompts) == 1 and "Hi." not in prompts[0]


def test_translated_blocks_go_to_cache_right_away(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    _run([Subtitle(0, 1, "Hi.")], cache=cache)
    again = TranslationCache(tmp_path, "m", "it")
    assert again.get("Hi.", char_budget(1.0, ReadabilityLimits())) == "it:Hi."


def test_retranslating_starts_from_source_text():
    sub = translated(Subtitle(0, 1, "Hi."), "Ciao.")
    out = _run([sub])
    assert out[0].text == "it:Hi." and out[0].source_text == "Hi."


def test_reel_translates_sentences_and_reflows():
    subs = [Subtitle(0, 1, "the slow"), Subtitle(1, 2, "channels.")]
    prompts = []
    out = _run(subs, "reel", translator=FakeTranslator(lambda p: (prompts.append(p),
                                                                   echo(p))[1]))
    assert len(prompts) == 1 and "1. [max" in prompts[0] and "2. [max" not in prompts[0]
    # punteggiatura leggera dei reel: niente punto in fondo
    assert " ".join(s.text for s in out) == "it:the slow channels"
    assert out[0].start == 0 and out[-1].end <= 2
    assert all(s.source_text for s in out)


def test_empty_cue_stays_empty_and_is_not_sent():
    prompts = []
    out = _run([Subtitle(0, 1, ""), Subtitle(1, 2, "Hi.")],
               translator=FakeTranslator(lambda p: (prompts.append(p), echo(p))[1]))
    assert [s.text for s in out] == ["", "it:Hi."]
    assert len(prompts) == 1


def test_progress_counts_units_and_text_gets_each_line():
    seen, lines = [], []
    _run([Subtitle(0, 1, "Hi."), Subtitle(1, 2, "Bye.")],
         on_progress=lambda d, t: seen.append((d, t)), on_text=lines.append)
    assert seen[-1] == (2, 2) and lines == ["it:Hi.", "it:Bye."]


def test_cancel_between_blocks_raises():
    ev = threading.Event()
    ev.set()
    with pytest.raises(TranslationCancelled):
        _run([Subtitle(0, 1, "Hi.")], cancel_event=ev)


def test_cancel_after_first_block_stops_and_keeps_cache(tmp_path):
    ev = threading.Event()
    cache = TranslationCache(tmp_path, "m", "it")
    subs = [Subtitle(i, i + 1, f"Line {i}.") for i in range(30)]
    calls = []

    def reply(p):
        calls.append(p)
        ev.set()                       # l'utente annulla durante il primo blocco
        return echo(p)

    with pytest.raises(TranslationCancelled):
        _run(subs, cache=cache, translator=FakeTranslator(reply), cancel_event=ev)
    assert len(calls) == 1
    assert TranslationCache(tmp_path, "m", "it").get(
        "Line 0.", char_budget(1.0, ReadabilityLimits())) == "it:Line 0."
