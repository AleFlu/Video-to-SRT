"""
test_translation_reflow.py — Reel e Dinamico tradotti: i sottotitoli si raggruppano in
frasi, la frase si traduce intera e si ridivide dentro i suoi tempi.
"""

from __future__ import annotations

from core.subtitle_model import Subtitle
from core.transcription_config import ReadabilityLimits
from core.translation_reflow import group_sentences, reflow, split_like

REEL = ReadabilityLimits().with_format("reel").layout_rules()
DYN = ReadabilityLimits().with_format("dinamico").layout_rules()


def _cue(a, b, t, sp=()):
    return Subtitle(a, b, t, speakers=sp)


def test_group_closes_on_punctuation_pause_speaker_and_cap():
    subs = [_cue(0, 1, "the slow"), _cue(1, 2, "channels."), _cue(2, 3, "Then"),
            _cue(4, 5, "after a pause"), _cue(5, 6, "x", ("2",))]
    assert group_sentences(subs) == [(0, 2), (2, 3), (3, 4), (4, 5)]
    long = [_cue(i, i + 1, "word") for i in range(10)]
    assert group_sentences(long) == [(0, 6), (6, 10)]


def test_group_closes_after_quote_and_on_char_cap():
    subs = [_cue(0, 1, 'He said "go!"'), _cue(1, 2, "and")]
    assert group_sentences(subs) == [(0, 1), (1, 2)]
    big = [_cue(i, i + 1, "x" * 90) for i in range(4)]
    assert group_sentences(big) == [(0, 2), (2, 4)]
    assert group_sentences([]) == []


def test_reflow_stays_inside_the_sentence_and_respects_reel_rules():
    src = [_cue(10.0, 11.0, "the slow"), _cue(11.0, 12.5, "channels of communication")]
    out = reflow(src, "i lenti canali di comunicazione", REEL)
    assert out[0].start == 10.0 and out[-1].end <= 12.5
    assert all(len(s.text) <= 32 and "\n" not in s.text for s in out)
    assert " ".join(s.text for s in out) == "i lenti canali di comunicazione"
    assert all(s.words == () and s.source_text for s in out)
    assert all(a.end <= b.start for a, b in zip(out, out[1:]))


def test_reflow_dynamic_makes_short_blocks():
    src = [_cue(0.0, 3.0, "we are going to the beach today")]
    out = reflow(src, "oggi andiamo al mare tutti insieme", DYN)
    assert len(out) >= 2 and all(len(s.text.split()) <= 3 for s in out)
    assert out[0].start == 0.0 and out[-1].end <= 3.0


def test_reflow_keeps_the_whole_original_sentence_and_speakers_from_first():
    src = [_cue(0.0, 2.0, "First part", ("1",)), _cue(2.0, 4.0, "second part", ("1",))]
    out = reflow(src, "prima parte della frase e poi la seconda parte", DYN)
    assert len(out) > 1
    assert all(s.source_text == "First part second part" for s in out)
    assert all(s.speakers == ("1",) for s in out)


def test_reflow_loses_no_original_text_when_pieces_are_fewer():
    # Revisione finale: 6 originali → 2 pezzi tradotti; prima metà del testo originale
    # spariva (ogni pezzo prendeva solo l'originale del sottotitolo più vicino)
    words = ["we are", "going to", "the beach", "with all", "our friends", "today."]
    src = [_cue(i * 0.5, (i + 1) * 0.5, w) for i, w in enumerate(words)]
    for rules in (DYN, REEL):
        out = reflow(src, "andiamo al mare con tutti gli amici oggi.", rules)
        kept = []
        for s in out:
            if not kept or kept[-1] != s.source_text:
                kept.append(s.source_text)
        assert " ".join(kept) == " ".join(words)


def test_reflow_of_an_already_translated_sentence_keeps_its_original_once():
    from core.subtitle_model import translated
    src = [translated(_cue(0.0, 2.0, "x"), "Ciao a tutti"),
           translated(_cue(2.0, 4.0, "x"), "di nuovo")]
    src = [replace_source(s, "Hello everyone again") for s in src]
    out = reflow(src, "Ciao di nuovo a tutti", REEL)
    assert all(s.source_text == "Hello everyone again" for s in out)


def replace_source(sub, text):
    from dataclasses import replace
    return replace(sub, source_text=text)


# ── Film: una frase spezzata tradotta intera torna nei suoi sottotitoli ─────

def test_split_like_cuts_where_the_original_was_cut():
    pieces = split_like(["Me and Vincent", "would have been satisfied with some coffee, right?"],
                        "Io e Vincent saremmo stati soddisfatti con un caffè, giusto?")
    assert pieces == ["Io e Vincent", "saremmo stati soddisfatti con un caffè, giusto?"]


def test_split_like_prefers_a_punctuation_mark_near_the_cut():
    pieces = split_like(["aaaa aaaa aaaa aaaa", "bbbb bbbb bbbb bbbb"],
                        "Sì, lo so bene. Ma adesso ascoltami tutto")
    assert pieces == ["Sì, lo so bene.", "Ma adesso ascoltami tutto"]


def test_split_like_never_leaves_a_piece_empty_and_loses_no_word():
    text = "uno due tre quattro"
    pieces = split_like(["a" * 50, "b", "c"], text)
    assert len(pieces) == 3 and all(pieces) and " ".join(pieces) == text


def test_split_like_gives_up_with_fewer_words_than_pieces():
    assert split_like(["one", "two", "three"], "uno due") is None


def test_split_like_never_ends_a_piece_on_an_article_or_preposition():
    # misurato su Pulp Fiction: "…se Bonnie torna a / casa e trova un cadavere"
    pieces = split_like(
        ["Don't you fucking realize, man, that if Bonnie comes home and finds",
         "a dead body in her house, I'm going to get divorced."],
        "Non ti rendi conto, amico, che se Bonnie torna a casa e trova un cadavere, "
        "mi divorzio.")
    assert pieces[0].split()[-1] not in {"a", "di", "il", "un", "che", "e", "se"}
    assert " ".join(pieces) == ("Non ti rendi conto, amico, che se Bonnie torna a casa e "
                                "trova un cadavere, mi divorzio.")
