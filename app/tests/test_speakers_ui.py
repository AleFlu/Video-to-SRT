"""
test_speakers_ui.py — Chi parla nell'interfaccia: scelta nella Home, nomi nella tabella,
cambio di voce e nome dall'Inspector (con annulla), dividi/unisci dei dialoghi, salvataggio.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QStyleOptionViewItem

from core.subtitle_model import Subtitle
from core.subtitle_table_model import COL_TEXT
from core.undo_commands import MergeWithNextCommand, SplitSubtitleCommand
from core.v2srt_io import load_project


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv)


def _subs():
    return [Subtitle(0.0, 1.0, "Arrivi?", speakers=("1",)),
            Subtitle(1.2, 2.5, "Tra un minuto.", speakers=("2",)),
            Subtitle(3.0, 4.0, "Senza voce.")]


@pytest.fixture
def timeline(app):
    from ui.subtitle_timeline import SubtitleTimeline
    tl = SubtitleTimeline()
    tl.load_subtitles(_subs(), {"2": "Ema"})
    yield tl
    tl.deleteLater()


# ── Home ─────────────────────────────────────────────────────────────────────

def test_home_speakers_choice(app, monkeypatch):
    from ui import home_widget
    from core.transcription_config import TranscriptionConfig
    monkeypatch.setattr(home_widget, "_speakers_unavailable_reason", lambda: "")
    home = home_widget.HomeWidget()
    assert home.speakers_combo.isEnabled()
    assert home.current_config().speakers == "off"
    home.speakers_combo.setCurrentIndex(home.speakers_combo.findData("3"))
    assert home.current_config().speakers == "3"
    home.apply_config(TranscriptionConfig(speakers="auto"))
    assert home.speakers_combo.currentData() == "auto"


def test_home_speakers_disabled_without_models(app, monkeypatch):
    from ui import home_widget
    from core.transcription_config import TranscriptionConfig
    monkeypatch.setattr(home_widget, "_speakers_unavailable_reason",
                        lambda: "modelli delle voci non inclusi")
    home = home_widget.HomeWidget()
    assert not home.speakers_combo.isEnabled()
    assert "non inclusi" in home.speakers_combo.toolTip()
    # il motivo si legge sotto il menu (prima sembrava un menu attivo che non si apriva)
    assert "non disponibile" in home._speakers_hint.full_text()
    assert "non inclusi" in home._speakers_hint.full_text()
    assert ":disabled" in home.speakers_combo.styleSheet()
    home.apply_config(TranscriptionConfig(speakers="2"))
    assert home.current_config().speakers == "2"     # il valore del file resta


def test_home_speakers_hint_says_recognition_is_slower(app, monkeypatch):
    from ui import home_widget
    monkeypatch.setattr(home_widget, "_speakers_unavailable_reason", lambda: "")
    home = home_widget.HomeWidget()
    assert "più veloce" in home._speakers_hint.full_text()          # "Una sola"
    home.speakers_combo.setCurrentIndex(home.speakers_combo.findData("auto"))
    hint = home._speakers_hint.full_text()
    assert "più lento" in hint and "10 s" in hint


def test_home_speakers_explains_what_changes_in_a_reel(app, monkeypatch):
    """Nei reel la scelta resta (interviste a due voci): taglia a ogni cambio di voce, ma
    senza dialoghi con il trattino."""
    from ui import home_widget
    monkeypatch.setattr(home_widget, "_speakers_unavailable_reason", lambda: "")
    home = home_widget.HomeWidget()
    assert "trattino" in home.speakers_combo.toolTip()
    assert "niente dialoghi" not in home.speakers_combo.toolTip()
    home.format_picker.reel_btn.click()
    assert home.speakers_combo.isEnabled()
    assert "niente dialoghi" in home.speakers_combo.toolTip()
    home.format_picker.film_btn.click()
    assert "niente dialoghi" not in home.speakers_combo.toolTip()


# ── Tabella e Inspector ──────────────────────────────────────────────────────

def test_table_shows_who_speaks(timeline):
    m = timeline.model
    assert [m.speaker_tag(r) for r in range(3)] == ["Persona 1", "Ema", ""]
    image = QImage(600, 40, QImage.Format_ARGB32)
    painter = QPainter(image)
    opt = QStyleOptionViewItem()
    opt.rect = image.rect()
    timeline.view.itemDelegate().paint(painter, opt, m.index(1, COL_TEXT))
    painter.end()


def test_inspector_changes_speaker_with_undo(timeline):
    insp = timeline.inspector
    insp.show_row(0)
    combo = insp.speaker_combos[0]
    assert combo.currentData() == "1" and insp.speaker_combos[1].isHidden()
    labels = [combo.itemText(i) for i in range(combo.count())]
    assert labels == ["Non indicata", "Persona 1", "Ema", "Persona 3 (nuova)"]
    combo.setCurrentIndex(combo.findData("2"))
    combo.activated.emit(combo.currentIndex())
    assert timeline.model.subtitle_at(0).speakers == ("2",)
    timeline.undo_stack.undo()
    assert timeline.model.subtitle_at(0).speakers == ("1",)
    combo.setCurrentIndex(combo.findData(""))
    combo.activated.emit(combo.currentIndex())
    assert timeline.model.subtitle_at(0).speakers == ()


def test_inspector_renames_speaker_with_undo(timeline, monkeypatch):
    insp = timeline.inspector
    insp.show_row(0)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("Nico", True)))
    insp.rename_btn.click()
    assert timeline.model.speaker_names() == {"1": "Nico", "2": "Ema"}
    assert insp.speaker_combos[0].currentText() == "Nico"
    timeline.undo_stack.undo()
    assert timeline.model.speaker_names() == {"2": "Ema"}
    insp.show_row(2)
    assert not insp.rename_btn.isEnabled()          # nessuna voce da rinominare


def test_merge_two_speakers_makes_a_dialogue_and_split_undoes_it(timeline):
    m = timeline.model
    timeline.undo_stack.push(MergeWithNextCommand(m, 0))
    merged = m.subtitle_at(0)
    assert merged.text == "- Arrivi?\n- Tra un minuto." and merged.speakers == ("1", "2")
    timeline.inspector.show_row(0)
    assert not timeline.inspector.speaker_combos[1].isHidden()
    timeline.undo_stack.push(SplitSubtitleCommand(m, 0, 3))
    a, b = m.subtitle_at(0), m.subtitle_at(1)
    assert (a.text, a.speakers, b.text, b.speakers) == ("Arrivi?", ("1",),
                                                        "Tra un minuto.", ("2",))
    assert a.start == 0.0 and a.end == b.start and b.end == 2.5
    timeline.undo_stack.undo()
    timeline.undo_stack.undo()
    assert [s.text for s in m.subtitles()][:2] == ["Arrivi?", "Tra un minuto."]


def test_split_keeps_the_speaker(timeline):
    m = timeline.model
    m.replace_subtitle(1, Subtitle(1.2, 2.5, "Tra un minuto arrivo", speakers=("2",)))
    SplitSubtitleCommand(m, 1, 10).redo()
    assert m.subtitle_at(1).speakers == m.subtitle_at(2).speakers == ("2",)


def test_split_dialogue_gives_each_line_its_words(timeline):
    m = timeline.model
    m.replace_subtitle(0, Subtitle(0.0, 2.0, "- Arrivi?\n- Tra un minuto.", speakers=("1", "2"),
                                   words=((0.0, 0.5, "Arrivi?"), (1.2, 1.4, "Tra"),
                                          (1.4, 1.5, "un"), (1.5, 1.9, "minuto."))))
    SplitSubtitleCommand(m, 0, 3).redo()
    assert [w[2] for w in m.subtitle_at(0).words] == ["Arrivi?"]
    assert [w[2] for w in m.subtitle_at(1).words] == ["Tra", "un", "minuto."]


# ── Salvataggio ──────────────────────────────────────────────────────────────

def test_project_save_keeps_names(app, tmp_path, monkeypatch):
    from ui.project_widget import ProjectWidget
    pw = ProjectWidget(1, ffmpeg_ok=True, model_ok=True)
    try:
        pw.workspace.timeline.load_subtitles(_subs(), {"1": "Nico"})
        monkeypatch.setattr(QFileDialog, "getSaveFileName",
                            staticmethod(lambda *a, **k: (str(tmp_path / "p.v2srt"), "")))
        pw.save_v2srt()
        project, _ = load_project(str(tmp_path / "p.v2srt"))
        assert project.speaker_names == {"1": "Nico"}
        assert [s.speakers for s in project.subtitles] == [("1",), ("2",), ()]
    finally:
        pw.teardown()
        pw._export_panel.close()
        pw.deleteLater()
