"""
test_language_versions.py — Da un progetto tradotto si esporta anche l'originale, o
italiano e originale insieme. Nei reel più pezzi italiani portano la stessa frase
originale: diventano un sottotitolo solo, con i tempi di tutta la frase (nei film ogni
sottotitolo è tradotto da solo e resta com'è).
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.language_versions import BILINGUAL, ORIGINAL, TRANSLATED, language_version
from core.subtitle_model import Subtitle, translated


def _film():
    return [translated(Subtitle(0.0, 1.0, "Hi.", words=((0.0, 0.5, "Hi."),),
                                speakers=("1",)), "Ciao."),
            translated(Subtitle(1.0, 2.0, "Bye."), "Addio.")]


def _reel():
    """Una frase ridivisa in due pezzi (``core.translation_reflow``) e una riga aggiunta
    a mano dopo la traduzione, senza originale."""
    whole = "We would have been fine with one choice."
    return [Subtitle(0.0, 1.2, "Ci sarebbe bastata", source_text=whole),
            Subtitle(1.2, 2.5, "una scelta sola.", source_text=whole),
            Subtitle(2.5, 3.0, "Davvero.")]


def test_translated_version_is_the_project_as_it_is():
    subs = _film()
    assert language_version(subs, TRANSLATED) == subs


def test_original_film_keeps_times_words_and_voices():
    out = language_version(_film(), ORIGINAL)
    assert [(s.start, s.end, s.text) for s in out] == [(0.0, 1.0, "Hi."), (1.0, 2.0, "Bye.")]
    assert out[0].words == ((0.0, 0.5, "Hi."),)
    assert out[0].speakers == ("1",)
    assert not any(s.source_text for s in out)


def test_original_reel_sentence_is_one_subtitle_over_its_pieces():
    out = language_version(_reel(), ORIGINAL, "reel")
    assert [(s.start, s.end, s.text) for s in out] == [
        (0.0, 2.5, "We would have been fine with one choice."),
        (2.5, 3.0, "Davvero.")]


def test_bilingual_puts_the_original_under_the_italian():
    out = language_version(_film(), BILINGUAL)
    assert [s.text for s in out] == ["Ciao.\nHi.", "Addio.\nBye."]
    assert out[0].words == ()                 # niente parole evidenziate a metà


def test_bilingual_reel_joins_the_italian_pieces_of_a_sentence():
    out = language_version(_reel(), BILINGUAL, "dinamico")
    assert [(s.start, s.end, s.text) for s in out] == [
        (0.0, 2.5, "Ci sarebbe bastata una scelta sola.\n"
                   "We would have been fine with one choice."),
        (2.5, 3.0, "Davvero.")]


def test_same_original_far_apart_is_not_merged():
    subs = [Subtitle(0.0, 1.0, "Sì.", source_text="Yes."),
            Subtitle(1.0, 2.0, "No.", source_text="No."),
            Subtitle(2.0, 3.0, "Sì.", source_text="Yes.")]
    assert [s.text for s in language_version(subs, ORIGINAL, "reel")] == ["Yes.", "No.", "Yes."]


def test_film_repeated_line_stays_two_subtitles():
    subs = [translated(Subtitle(0.0, 1.0, "No."), "No."),
            translated(Subtitle(1.0, 2.0, "No."), "No.")]
    assert [(s.start, s.end) for s in language_version(subs, ORIGINAL, "film")] == [
        (0.0, 1.0), (1.0, 2.0)]
