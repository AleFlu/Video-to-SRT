"""
test_translation_editor.py — Traduzione dall'editor: "Mostra originale" (colonna in sola
lettura, visibile solo nei progetti tradotti, ricordata), "Traduci in italiano" su un SRT
importato (chiede la lingua dell'originale, un solo passo di annullamento) e l'etichetta
"en → it" nella toolbar.
"""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

import platform_support
from core.subtitle_model import Subtitle, translated
from core.subtitle_table_model import COL_SOURCE


@pytest.fixture
def app():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def timeline(app):
    from ui.subtitle_timeline import SubtitleTimeline
    tl = SubtitleTimeline()
    yield tl
    tl.deleteLater()


def test_show_source_toggle_visibility(timeline):
    timeline.load_subtitles([Subtitle(0, 1, "Ciao.")])
    assert not timeline.act_show_source.isVisible()
    assert timeline.view.isColumnHidden(COL_SOURCE)
    timeline.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao.")])
    assert timeline.act_show_source.isVisible()


def test_show_source_shows_column_and_is_remembered(timeline, app):
    timeline.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao.")])
    timeline.act_show_source.setChecked(True)
    assert not timeline.view.isColumnHidden(COL_SOURCE)
    assert QSettings("VideoSRT", "v2").value("editor/show_source") in (True, "true")
    from ui.subtitle_timeline import SubtitleTimeline
    other = SubtitleTimeline()
    other.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao.")])
    assert other.act_show_source.isChecked()
    assert not other.view.isColumnHidden(COL_SOURCE)
    other.load_subtitles([Subtitle(0, 1, "Ciao.")])       # niente originale: colonna nascosta
    assert other.view.isColumnHidden(COL_SOURCE)
    other.deleteLater()


def test_translate_action_visibility(timeline):
    timeline.load_subtitles([])
    assert not timeline.act_translate.isVisible()
    timeline.load_subtitles([Subtitle(0, 1, "Hi.")])
    assert timeline.act_translate.isVisible()
    timeline.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao.")])
    assert not timeline.act_translate.isVisible()
    # tradotto in parte (es. la seconda metà di un "Dividi", che non ha originale): il
    # testo senza originale è già italiano, ritradurlo lo rovinerebbe
    timeline.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao."),
                             Subtitle(1, 2, "a tutti.")])
    assert not timeline.act_translate.isVisible()


def test_translate_action_emits_request(timeline):
    got = []
    timeline.translate_requested.connect(lambda: got.append(True))
    timeline.load_subtitles([Subtitle(0, 1, "Hi.")])
    timeline.act_translate.trigger()
    assert got == [True]


# ── Dal progetto: SRT importato → Traduci in italiano ─────────────────────────

class _FakeTranslation(QObject):
    status = Signal(str)
    progress = Signal(float)
    text = Signal(str)
    finished = Signal(list)
    failed = Signal(str)
    cancelled = Signal()
    started = []
    how = "ok"

    def __init__(self, subs, **kw):
        super().__init__()
        self._subs = subs
        _FakeTranslation.started.append(kw)

    def request_cancel(self):
        pass

    def run(self):
        if _FakeTranslation.how == "cancel":
            self.cancelled.emit()
        elif _FakeTranslation.how == "fail":
            self.failed.emit("memoria finita")
        else:
            self.finished.emit([translated(s, "Ciao.") for s in self._subs])


@pytest.fixture
def project(app, monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(platform_support, "app_cache_dir", lambda: cache)
    monkeypatch.setattr(platform_support, "legacy_cache_dirs", lambda: [])
    import ui.progress_widget as prw
    import ui.project_widget as pjw
    monkeypatch.setattr(prw, "TranslationWorker", _FakeTranslation)
    monkeypatch.setattr(pjw, "llama_unavailable_reason", lambda: "")
    monkeypatch.setattr(pjw, "resolve_model", lambda custom="": tmp_path / "m.gguf")
    _FakeTranslation.started = []
    _FakeTranslation.how = "ok"
    srt = tmp_path / "film.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi.\n\n"
                   "2\n00:00:01,000 --> 00:00:02,000\nBye.\n", encoding="utf-8")
    from ui.project_widget import ProjectWidget
    pw = ProjectWidget(1, ffmpeg_ok=True, model_ok=True)
    pw._load_srt(str(srt))

    def run_all():
        deadline = time.monotonic() + 5
        idle = 0
        while time.monotonic() < deadline and idle < 20:
            QApplication.processEvents()
            idle = 0 if pw.progress.is_running() else idle + 1
            time.sleep(0.005)

    yield SimpleNamespace(pw=pw, run_all=run_all)
    pw.teardown()


def test_translate_imported_srt_asks_source_language(project, monkeypatch):
    asked = []

    def get_item(parent, title, label, items, current=0, editable=False):
        asked.append(list(items))
        return "Inglese", True

    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(get_item))
    pw = project.pw
    pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    assert asked and asked[0][0] == "Automatica" and "Inglese" in asked[0]
    assert _FakeTranslation.started[0]["source_lang"] == "en"
    tl = pw.workspace.timeline
    assert [s.text for s in tl.get_subtitles()] == ["Ciao.", "Ciao."]
    assert tl.get_subtitles()[0].source_text == "Hi."
    assert tl.undo_stack.count() == 1                       # un solo passo di annullamento
    assert (pw.project.source_language, pw.project.target_language) == ("en", "it")
    assert tl.project_info_label.text().endswith("en → it")
    assert pw.is_editor_current()                          # si torna all'editor
    tl.undo_stack.undo()
    assert [s.text for s in tl.get_subtitles()] == ["Hi.", "Bye."]


def test_translate_with_unknown_language_uses_auto(project, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: ("Automatica", True)))
    project.pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    assert _FakeTranslation.started[0]["source_lang"] == "auto"


def test_translate_language_dialog_cancelled_does_nothing(project, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(lambda *a, **k: ("", False)))
    project.pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    assert _FakeTranslation.started == []
    assert project.pw.is_editor_current()


def test_translate_cancelled_returns_to_editor_unchanged(project, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: ("Inglese", True)))
    _FakeTranslation.how = "cancel"
    pw = project.pw
    pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    tl = pw.workspace.timeline
    assert [s.text for s in tl.get_subtitles()] == ["Hi.", "Bye."]
    assert tl.undo_stack.count() == 0
    assert pw.is_editor_current()


def test_translate_from_menu_on_partly_translated_project_changes_nothing(project,
                                                                          monkeypatch):
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: ("Inglese", True)))
    pw = project.pw
    tl = pw.workspace.timeline
    tl.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao."), Subtitle(1, 2, "a tutti.")])
    shown = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda parent, title, text, *a: shown.append(text)))
    tl.act_translate.trigger()                 # dal menu Modifica: l'azione scatta lo stesso
    project.run_all()
    assert _FakeTranslation.started == []
    assert [s.text for s in tl.get_subtitles()] == ["Ciao.", "a tutti."]
    assert any("già tradott" in s for s in shown)


def test_translate_from_editor_releases_whisper_first(project, monkeypatch):
    import engine
    released = []
    monkeypatch.setattr(engine, "release_model", lambda: released.append(True))
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: ("Inglese", True)))
    project.pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    assert released == [True]
    assert _FakeTranslation.started


def test_main_menu_translate_follows_the_active_project(app):
    """Bug: "Traduci in italiano…" del menu Modifica restava anche nei progetti già
    tradotti (si nascondeva solo l'azione dell'editor) e il clic non faceva nulla."""
    from ui.main_window import MainWindow
    win = MainWindow(ffmpeg_ok=True, model_ok=True)
    try:
        tl = win._active().timeline
        tl.load_subtitles([Subtitle(0, 1, "Hi.")])
        assert win.act_translate.isVisible()
        tl.load_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao.")])
        assert not win.act_translate.isVisible()
        win._new_project()                       # progetto vuoto: niente da tradurre
        assert not win.act_translate.isVisible()
        win.proj_tab_bar.select_tab(0)           # di nuovo il progetto tradotto
        assert not win.act_translate.isVisible()
        tl.load_subtitles([Subtitle(0, 1, "Hi.")])
        assert win.act_translate.isVisible()
    finally:
        for pw in win._projects:
            pw.teardown()
            pw._export_panel.close()
        win.deleteLater()


def test_already_italian_is_said_in_a_window(project, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda parent, title, text, *a: shown.append(text)))
    pw = project.pw
    pw.project.source_language = "it"
    pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    assert _FakeTranslation.started == []
    assert shown and "italiano" in shown[0]


def test_failed_translation_from_the_editor_is_said_in_a_window(project, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: ("Inglese", True)))
    shown = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda parent, title, text, *a: shown.append(text)))
    _FakeTranslation.how = "fail"
    project.pw.workspace.timeline.act_translate.trigger()
    project.run_all()
    assert project.pw.is_editor_current()
    assert shown and "memoria finita" in shown[0]
