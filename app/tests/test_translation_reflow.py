"""
test_translation_reflow.py — Reel e Dinamico tradotti: i sottotitoli si raggruppano in
frasi, la frase si traduce intera e si ridivide dentro i suoi tempi.
"""

from __future__ import annotations

from core.subtitle_model import Subtitle
from core.transcription_config import ReadabilityLimits
from core.translation_reflow import group_sentences, reflow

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


def test_reflow_takes_source_from_nearest_original_and_speakers_from_first():
    src = [_cue(0.0, 2.0, "First part", ("1",)), _cue(2.0, 4.0, "second part", ("1",))]
    out = reflow(src, "prima parte della frase e poi la seconda parte", DYN)
    assert out[0].source_text == "First part" and out[-1].source_text == "second part"
    assert all(s.speakers == ("1",) for s in out)
