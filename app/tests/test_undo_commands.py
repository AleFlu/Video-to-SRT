"""test_undo_commands.py — Test per core/undo_commands.py"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QApplication

from core.subtitle_model import Subtitle
from core.subtitle_table_model import SubtitleTableModel, COL_START, COL_END, COL_TEXT
from core.undo_commands import (
    EditFieldCommand, DeleteSubtitleCommand, SplitSubtitleCommand,
    MergeWithNextCommand, ReplaceAllCommand,
)


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def model():
    return SubtitleTableModel([
        Subtitle(0, 2, "uno due tre quattro"),
        Subtitle(2, 4, "cinque"),
        Subtitle(4, 6, "sei"),
    ])


def _texts(m):
    return [s.text for s in m.subtitles()]


# ── EditFieldCommand ──────────────────────────────────────────────────────────

def test_text_edits_merge_into_single_undo(model):
    stack = QUndoStack()
    stack.push(EditFieldCommand(model, 0, COL_TEXT, "uno due tre quattro", "a", "Modifica"))
    stack.push(EditFieldCommand(model, 0, COL_TEXT, "a", "ab", "Modifica"))
    assert stack.count() == 1
    assert model.subtitle_at(0).text == "ab"
    stack.undo()
    assert model.subtitle_at(0).text == "uno due tre quattro"


def test_text_edits_on_different_rows_do_not_merge(model):
    stack = QUndoStack()
    stack.push(EditFieldCommand(model, 0, COL_TEXT, "uno due tre quattro", "x", "m"))
    stack.push(EditFieldCommand(model, 1, COL_TEXT, "cinque", "y", "m"))
    assert stack.count() == 2


@pytest.mark.parametrize("col,attr,old,new1,new2,val1", [
    (COL_START, "start", 0.0, "00:00.500", "00:01.000", 0.5),
    (COL_END, "end", 2.0, "00:03.000", "00:04.000", 3.0),
])
def test_time_edits_do_not_merge(model, col, attr, old, new1, new2, val1):
    stack = QUndoStack()
    stack.push(EditFieldCommand(model, 0, col, old, new1, "t"))
    stack.push(EditFieldCommand(model, 0, col, new1, new2, "t"))
    assert stack.count() == 2
    stack.undo()
    # Un solo passo indietro: resta applicato il primo valore
    assert getattr(model.subtitle_at(0), attr) == pytest.approx(val1)


def test_merge_with_rejects_non_text_directly(model):
    a = EditFieldCommand(model, 0, COL_START, 0.0, "1", "t")
    b = EditFieldCommand(model, 0, COL_START, "1", "2", "t")
    assert a.mergeWith(b) is False
    assert a.new_value == "1"


# ── Delete / Split / Merge / ReplaceAll ───────────────────────────────────────

def test_delete_undo_redo(model):
    stack = QUndoStack()
    stack.push(DeleteSubtitleCommand(model, [0, 2]))
    assert _texts(model) == ["cinque"]
    stack.undo()
    assert _texts(model) == ["uno due tre quattro", "cinque", "sei"]
    stack.redo()
    assert _texts(model) == ["cinque"]


def test_split_undo_redo(model):
    stack = QUndoStack()
    stack.push(SplitSubtitleCommand(model, 0, 7))
    assert model.rowCount() == 4
    left, right = model.subtitle_at(0), model.subtitle_at(1)
    assert left.end == pytest.approx(right.start)
    assert (left.text + " " + right.text) == "uno due tre quattro"
    stack.undo()
    assert model.rowCount() == 3 and model.subtitle_at(0).text == "uno due tre quattro"


def test_split_without_space_is_noop(model):
    stack = QUndoStack()
    stack.push(SplitSubtitleCommand(model, 1, 3))   # "cinque": nessuno spazio
    assert model.rowCount() == 3


def test_merge_with_next_undo_redo(model):
    stack = QUndoStack()
    stack.push(MergeWithNextCommand(model, 1))
    assert _texts(model)[1] == "cinque sei"
    assert model.subtitle_at(1).end == 6
    stack.undo()
    assert _texts(model) == ["uno due tre quattro", "cinque", "sei"]


def test_replace_all_single_undo(model):
    stack = QUndoStack()
    stack.push(ReplaceAllCommand(model, [(0, "uno due tre quattro", "A"), (2, "sei", "B")]))
    assert _texts(model) == ["A", "cinque", "B"]
    assert stack.count() == 1
    stack.undo()
    assert _texts(model) == ["uno due tre quattro", "cinque", "sei"]


# ── Sottotitoli tradotti: testo originale ─────────────────────────────────────

@pytest.fixture
def translated_model():
    from core.subtitle_model import translated
    return SubtitleTableModel([
        translated(Subtitle(0, 2, "Hello everyone", words=((0.0, 0.8, "Hello"),
                                                           (0.9, 2.0, "everyone"))),
                   "Ciao a tutti"),
        translated(Subtitle(2, 3, "Hello", uncertain=("Hello",)), "Ciao"),
        translated(Subtitle(3, 4, "there.", uncertain=("there.",)), "lì."),
    ])


def test_split_keeps_source_on_first_half(translated_model):
    stack = QUndoStack()
    stack.push(SplitSubtitleCommand(translated_model, 0, 4))
    left, right = translated_model.subtitle_at(0), translated_model.subtitle_at(1)
    assert (left.text, right.text) == ("Ciao", "a tutti")
    assert left.source_text == "Hello everyone" and len(left.source_words) == 2
    assert right.source_text == "" and right.source_words == () and right.source_uncertain == ()
    stack.undo()
    assert translated_model.subtitle_at(0).text == "Ciao a tutti"
    assert translated_model.subtitle_at(0).source_text == "Hello everyone"


def test_split_dialogue_keeps_source_on_first_line():
    from core.subtitle_model import translated
    m = SubtitleTableModel([translated(
        Subtitle(0, 2, "- Hi.\n- Hey.", speakers=("1", "2")), "- Ciao.\n- Ehi.")])
    QUndoStack().push(SplitSubtitleCommand(m, 0, 5))
    assert m.subtitle_at(0).source_text == "- Hi.\n- Hey."
    assert m.subtitle_at(1).source_text == ""


def test_merge_joins_source_text(translated_model):
    stack = QUndoStack()
    stack.push(MergeWithNextCommand(translated_model, 1))
    merged = translated_model.subtitle_at(1)
    assert merged.text == "Ciao lì."
    assert merged.source_text == "Hello there."
    assert merged.source_uncertain == ("Hello", "there.")
    stack.undo()
    assert translated_model.subtitle_at(1).source_text == "Hello"


def test_moving_translated_subtitle_shifts_source_words():
    from core.subtitle_model import translated
    from core.undo_commands import MoveSubtitleCommand, ShiftWordsCommand
    m = SubtitleTableModel([translated(
        Subtitle(0, 2, "Hello everyone", words=((0.0, 0.8, "Hello"), (0.9, 2.0, "everyone"))),
        "Ciao a tutti")])
    stack = QUndoStack()
    stack.push(MoveSubtitleCommand(m, 0, 5.0, 7.0))
    assert m.subtitle_at(0).source_words[0][:2] == (5.0, 5.8)
    stack.undo()
    stack.push(ShiftWordsCommand(m, 0, 1.0))
    assert m.subtitle_at(0).source_words[1][:2] == (1.9, 3.0)


# ── Traduzione dall'editor: un solo passo di annullamento ─────────────────────

def test_replace_subtitles_is_one_undo_step(model):
    from core.subtitle_model import translated
    from core.undo_commands import ReplaceSubtitlesCommand
    old = list(model.subtitles())
    stack = QUndoStack()
    stack.push(ReplaceSubtitlesCommand(model, [translated(s, "x") for s in old]))
    assert _texts(model) == ["x"] * len(old)
    assert stack.count() == 1 and stack.undoText() == "Traduci in italiano"
    stack.undo()
    assert _texts(model) == [s.text for s in old]
    assert all(not s.source_text for s in model.subtitles())
    stack.redo()
    assert model.subtitle_at(0).source_text == old[0].text
