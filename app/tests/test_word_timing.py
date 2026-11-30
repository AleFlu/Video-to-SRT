"""
test_word_timing.py — Parole con i tempi dentro i sottotitoli: salvataggio, riallineamento
al testo e ai tempi attuali, dividi e unisci.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtGui import QUndoStack

from core.subtitle_model import Subtitle
from core.subtitle_table_model import SubtitleTableModel
from core.undo_commands import MergeWithNextCommand, SplitSubtitleCommand
from core.word_timing import active_word, word_spans

WORDS = ((1.0, 1.4, "ciao"), (1.5, 1.7, "a"), (1.8, 2.4, "tutti"))


def _sub(text="ciao a tutti", start=1.0, end=3.0, words=WORDS):
    return Subtitle(start=start, end=end, text=text, words=words)


def test_unchanged_text_keeps_whisper_times():
    assert word_spans(_sub()) == list(WORDS)


def test_typography_changes_keep_times():
    spans = word_spans(_sub("Ciao, a tutti."))
    assert [s[:2] for s in spans] == [w[:2] for w in WORDS]
    assert [s[2] for s in spans] == ["Ciao,", "a", "tutti."]


def test_added_word_takes_the_free_time_after():
    spans = word_spans(_sub("ciao a tutti voi"))
    assert spans[:3] == list(WORDS)
    assert spans[3] == (2.4, 3.0, "voi")


def test_corrected_word_takes_the_time_between_neighbours():
    words = ((0.0, 0.3, "chat"), (0.3, 0.6, "gpt"), (0.7, 1.0, "dice"))
    spans = word_spans(_sub("ChatGPT dice", 0.0, 1.2, words))
    assert spans == [(0.0, 0.7, "ChatGPT"), (0.7, 1.0, "dice")]


def test_moved_subtitle_moves_its_words():
    spans = word_spans(_sub(start=11.0, end=13.0))
    assert [s[:2] for s in spans] == [(11.0, 11.4), (11.5, 11.7), (11.8, 12.4)]


def test_trimmed_start_clamps_words_inside_the_subtitle():
    spans = word_spans(_sub(start=1.6, end=3.0))
    assert spans[0][:2] == (1.6, 1.6)
    assert all(1.6 <= a <= b <= 3.0 for a, b, _ in spans)


def test_without_words_time_is_shared_by_characters():
    spans = word_spans(_sub("aa bbbb", 0.0, 0.8, ()))
    assert spans == [(0.0, 0.3, "aa"), (0.3, 0.8, "bbbb")]


def test_spans_are_always_ordered_and_inside():
    words = ((5.0, 5.2, "x"), (1.0, 9.0, "y"))
    spans = word_spans(_sub("x y z", 1.0, 2.0, words))
    for (a, b, _), (c, _d, _) in zip(spans, spans[1:]):
        assert a <= b and b <= 2.0 and a <= c


def test_active_word_stays_on_the_last_started_word():
    spans = list(WORDS)
    assert active_word(spans, 0.5) == -1
    assert active_word(spans, 1.45) == 0        # pausa dopo "ciao"
    assert active_word(spans, 2.0) == 2


def test_words_survive_saving_and_old_projects_load():
    d = _sub().to_dict()
    assert d["words"] == [[1.0, 1.4, "ciao"], [1.5, 1.7, "a"], [1.8, 2.4, "tutti"]]
    assert Subtitle.from_dict(d).words == WORDS
    old = {"start": 1.0, "end": 2.0, "text": "ciao"}
    assert Subtitle.from_dict(old).words == ()
    assert "words" not in Subtitle.from_dict(old).to_dict()
    bad = dict(d, words=[[1, 2], ["x", 2, "a"], [3, 2, "rovescio"], [1, 2, "ok"]])
    assert Subtitle.from_dict(bad).words == ((1.0, 2.0, "ok"),)


@pytest.fixture
def model(app):
    m = SubtitleTableModel()
    m.set_subtitles([_sub(), Subtitle(5.0, 6.0, "fine", words=((5.1, 5.6, "fine"),))])
    return m


def test_split_cuts_at_the_first_word_of_the_second_half(model):
    stack = QUndoStack()
    stack.push(SplitSubtitleCommand(model, 0, len("ciao a")))
    left, right = model.subtitle_at(0), model.subtitle_at(1)
    assert (left.text, right.text) == ("ciao a", "tutti")
    assert left.end == right.start == 1.8
    assert left.words == WORDS[:2] and right.words == WORDS[2:]
    stack.undo()
    assert model.subtitle_at(0).words == WORDS


def test_merge_joins_the_words(model):
    stack = QUndoStack()
    stack.push(MergeWithNextCommand(model, 0))
    assert model.subtitle_at(0).words == WORDS + ((5.1, 5.6, "fine"),)


@pytest.fixture
def timeline(app):
    from ui.subtitle_timeline import SubtitleTimeline
    tl = SubtitleTimeline()
    tl.load_subtitles([_sub(), Subtitle(5.0, 6.0, "fine")])
    yield tl
    tl.deleteLater()


def test_dragging_the_whole_subtitle_moves_its_words(timeline):
    tl = timeline
    tl.set_timing(0, 1.3, 3.3)
    assert tl.model.subtitle_at(0).words == ((1.3, 1.7, "ciao"), (1.8, 2.0, "a"),
                                             (2.1, 2.7, "tutti"))
    assert tl.undo_stack.count() == 1
    tl.undo_stack.undo()
    assert tl.model.subtitle_at(0).words == WORDS


def test_trimming_an_edge_leaves_the_words_where_they_are_said(timeline):
    tl = timeline
    tl.set_timing(0, 1.2, 3.0)
    assert tl.model.subtitle_at(0).words == WORDS


def test_moving_into_another_pause_moves_the_words(timeline):
    tl = timeline
    tl.move_subtitle(0, 7.0, 9.0)
    moved = [s for s in tl.model.subtitles() if s.text == "ciao a tutti"][0]
    assert moved.words[0] == (7.0, 7.4, "ciao")
