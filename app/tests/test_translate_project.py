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


def test_film_translates_a_split_sentence_whole_and_keeps_its_cuts():
    # "Me and Vincent / would have been satisfied": tradotte a metà, soggetto e verbo non
    # si parlano ("Io e Vincent / avremmo bastato"). Si traduce la frase intera e la si
    # rimette nei due sottotitoli, con i loro tempi e i loro originali
    subs = [Subtitle(0, 1, "Me and Vincent"), Subtitle(1.1, 4, "would be happy, right?"),
            Subtitle(5, 6, "Bye.")]
    prompts = []
    out = _run(subs, translator=FakeTranslator(lambda p: (prompts.append(p), echo(p))[1]))
    assert "1. [max 78] Me and Vincent would be happy, right?" in prompts[0]
    assert "2. [max 20] Bye." in prompts[0] and "3. [max" not in prompts[0]
    assert [(s.start, s.end) for s in out] == [(0, 1), (1.1, 4), (5, 6)]
    assert " ".join(s.text for s in out[:2]) == "it:Me and Vincent would be happy, right?"
    assert all(s.text for s in out)
    assert [s.source_text for s in out] == ["Me and Vincent", "would be happy, right?", "Bye."]


def test_film_dialogue_is_never_joined_to_the_next_cue():
    subs = [Subtitle(0, 1, "- Are you\n- Maybe"), Subtitle(1.1, 2, "there.")]
    out = _run(subs)
    assert [s.text for s in out] == ["- it:Are you\n- it:Maybe", "it:there."]


def test_film_cues_after_a_long_pause_are_not_joined():
    out = _run([Subtitle(0, 1, "So"), Subtitle(3, 4, "anyway.")])
    assert [s.text for s in out] == ["it:So", "it:anyway."]


def test_resume_asks_only_missing_units(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    subs = [Subtitle(0, 1, "Hi."), Subtitle(1.5, 3, "Bye.")]
    cache.put_many([("Hi.", char_budget(1.0, ReadabilityLimits()), "Ciao.")], _context("en"))
    prompts = []
    fake = FakeTranslator(lambda p: (prompts.append(p), echo(p))[1])
    out = _run(subs, cache=cache, translator=fake)
    assert out[0].text == "Ciao." and out[1].text == "it:Bye."
    assert len(prompts) == 1 and "Hi." not in prompts[0]


def test_translated_blocks_go_to_cache_right_away(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    _run([Subtitle(0, 1, "Hi.")], cache=cache)
    again = TranslationCache(tmp_path, "m", "it")
    assert again.get("Hi.", char_budget(1.0, ReadabilityLimits()), _context("en")) == "it:Hi."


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
        "Line 0.", char_budget(1.0, ReadabilityLimits()), _context("en")) == "it:Line 0."


# ── Righe che non sono una traduzione: vuote o un rifiuto del modello ────────

def _replying(*replies):
    """Traduttore finto che dà le risposte in ordine (l'ultima si ripete)."""
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return replies[min(len(calls), len(replies)) - 1]
    return FakeTranslator(reply), calls


def test_empty_line_is_asked_again(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    fake, calls = _replying("1. ", "1. Ciao.")
    out = _run([Subtitle(0, 1, "Hi.")], cache=cache, translator=fake)
    assert out[0].text == "Ciao." and len(calls) == 2
    assert cache.get("Hi.", char_budget(1.0, ReadabilityLimits()),
                     _context("en")) == "Ciao."


def test_line_never_translated_keeps_the_original_and_is_not_cached(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    fake, _ = _replying("1. I'm sorry, but I can't translate this content.")
    out = _run([Subtitle(0, 1, "Hi."), Subtitle(2, 3, "")], cache=cache, translator=fake)
    # meglio la riga originale da sistemare a mano che un sottotitolo vuoto o un rifiuto
    assert out[0].text == "Hi." and out[0].source_text == "Hi."
    assert cache.get("Hi.", char_budget(1.0, ReadabilityLimits()), _context("en")) is None
    # e la volta dopo si riprova
    fake2, calls2 = _replying("1. Ciao.")
    assert _run([Subtitle(0, 1, "Hi.")], cache=cache, translator=fake2)[0].text == "Ciao."
    assert calls2


@pytest.mark.parametrize("line", [
    "Mi dispiace.", "Non posso aiutarti.", "Scusa, non posso.", "I can't.",
])
def test_ordinary_lines_that_sound_like_a_refusal_are_kept(line):
    fake, calls = _replying(f"1. {line}")
    assert _run([Subtitle(0, 1, "x")], translator=fake)[0].text == line
    assert len(calls) == 1


@pytest.mark.parametrize("line", [
    "I'm sorry, but I can't translate this content.",
    "I cannot help with that request.",
    "Mi dispiace, ma non posso tradurre questo contenuto.",
    "As an AI language model, I cannot provide that.",
])
def test_refusals_are_recognised(line):
    from core.translate_project import is_unusable
    assert is_unusable(line) and is_unusable("   ")
    assert not is_unusable("Ciao.")


# ── Cache: vale solo per la stessa lingua d'origine e lo stesso glossario ────

def _context(source_lang, glossary=()):
    from core.translate_project import cache_context
    return cache_context(source_lang, glossary)


def test_cache_is_not_reused_with_another_glossary_or_source_language(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    _run([Subtitle(0, 1, "Hi.")], cache=cache)
    prompts = []
    fake = FakeTranslator(lambda p: (prompts.append(p), echo(p))[1])
    _run([Subtitle(0, 1, "Hi.")], cache=cache, translator=fake)
    assert prompts == []                                   # stessa richiesta: dalla cache
    _run([Subtitle(0, 1, "Hi.")], cache=cache, translator=fake, glossary=["Hi"])
    assert len(prompts) == 1 and "Keep these terms unchanged: Hi" in prompts[0]
    translate_subtitles([Subtitle(0, 1, "Hi.")], fake, subtitle_format="film",
                        source_lang="es", target_lang="it", cache=cache)
    assert len(prompts) == 2


def test_interrupted_block_raises_and_its_half_reply_is_not_cached(tmp_path):
    """Il traduttore si ferma a metà risposta: annullato, e niente di quel blocco in cache."""
    from core.translator import TranslationStopped
    ev = threading.Event()
    cache = TranslationCache(tmp_path, "m", "it")

    class Stoppable(FakeTranslator):
        def complete(self, prompt):
            assert self.should_stop is not None and not self.should_stop()
            ev.set()                           # l'utente preme Interrompi a metà
            assert self.should_stop()
            raise TranslationStopped()

    with pytest.raises(TranslationCancelled):
        _run([Subtitle(0, 1, "Hi.")], cache=cache, translator=Stoppable(echo),
             cancel_event=ev)
    assert TranslationCache(tmp_path, "m", "it").get(
        "Hi.", char_budget(1.0, ReadabilityLimits()), _context("en")) is None
