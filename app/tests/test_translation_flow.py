"""
test_translation_flow.py — Avvia → trascrizione → traduzione, con worker finti: il video
inglese esce tradotto, l'italiano rilevato no, annullare lascia il progetto trascritto
(e l'autosave), il download del modello si chiede all'avvio.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

import platform_support
from core.subtitle_model import Subtitle, translated
from core.transcription_config import TranscriptionConfig


class _FakeTranscription(QObject):
    status = Signal(str)
    progress = Signal(float)
    text = Signal(float, str)
    audio = Signal(float, float)
    language = Signal(str)
    finished = Signal(list)
    failed = Signal(str)
    cancelled = Signal()
    plan = {}

    def __init__(self, params):
        super().__init__()

    def request_cancel(self):
        pass

    def run(self):
        self.language.emit(self.plan["language"])
        self.finished.emit(list(self.plan["segments"]))


class _FakeTranslation(QObject):
    status = Signal(str)
    progress = Signal(float)
    text = Signal(str)
    finished = Signal(list)
    failed = Signal(str)
    cancelled = Signal()
    downloaded = Signal(object)
    plan = {}
    started = []
    gate = threading.Event()          # download finito (con plan["download"] == "wait")

    def __init__(self, subs, **kw):
        super().__init__()
        self._subs = subs
        self.kw = kw
        self._stop = threading.Event()
        _FakeTranslation.started.append(kw)

    def request_cancel(self):
        self._stop.set()

    def run(self):
        if self.kw.get("download_only"):
            if self.plan.get("download") == "wait":
                self.gate.wait(5)
            self.downloaded.emit(Path("scaricato.gguf"))
            return
        how = self.plan.get("how", "ok")
        if how in ("wait", "half"):             # gira finché non lo si ferma
            if how == "half":
                self.progress.emit(0.5)
            self._stop.wait(5)
            how = "cancel"
        if how == "cancel":
            self.cancelled.emit()
        elif how == "fail":
            self.failed.emit("memoria finita")
        else:
            # come il worker vero: prima la parte già in cache, poi il resto
            self.progress.emit(self.plan.get("cached", 0.0))
            self.progress.emit(1.0)
            self.finished.emit(self.plan["fn"](self._subs))


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    QApplication.instance() or QApplication(sys.argv)
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(platform_support, "app_cache_dir", lambda: cache)
    monkeypatch.setattr(platform_support, "legacy_cache_dirs", lambda: [])
    import ui.progress_widget as prw
    import ui.project_widget as pjw
    monkeypatch.setattr(prw, "TranscriptionWorker", _FakeTranscription)
    monkeypatch.setattr(prw, "TranslationWorker", _FakeTranslation)
    monkeypatch.setattr(pjw, "llama_unavailable_reason", lambda: "")
    monkeypatch.setattr(pjw, "resolve_model", lambda custom="": tmp_path / "m.gguf")
    released = []
    import engine
    monkeypatch.setattr(engine, "release_model", lambda: released.append(True))
    _FakeTranscription.plan = {}
    _FakeTranslation.plan = {"fn": lambda subs: [translated(s, "Ciao.") for s in subs]}
    _FakeTranslation.started = []
    _FakeTranslation.gate = threading.Event()

    def transcription(segments, language):
        _FakeTranscription.plan = {"segments": segments, "language": language}

    def run_all(pw):
        deadline = time.monotonic() + 5
        idle = 0
        while time.monotonic() < deadline and idle < 20:
            QApplication.processEvents()
            idle = 0 if pw.progress.is_running() else idle + 1
            time.sleep(0.005)

    return SimpleNamespace(transcription=transcription, run_all=run_all, released=released,
                           translation=_FakeTranslation, tmp=tmp_path)


@pytest.fixture
def project(fakes, monkeypatch):
    from ui.project_widget import ProjectWidget
    pw = ProjectWidget(1, ffmpeg_ok=True, model_ok=True)
    monkeypatch.setattr(pw, "_confirm_model_download", lambda model: True)
    yield pw
    pw.teardown()


def _start(pw, tmp, language, target):
    clip = tmp / "clip.mp4"
    clip.write_bytes(b"x" * 10)
    pw.home.apply_config(TranscriptionConfig(language=language, target_language=target))
    pw.home._on_file_selected(str(clip))
    pw._on_start_requested(str(clip), pw.home._get_settings())


SEG = [{"start": 0.0, "end": 1.0, "text": "Hi."}]


def test_english_video_is_translated_after_transcription(project, fakes):
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert [s.text for s in project.project.subtitles] == ["Ciao."]
    assert project.project.subtitles[0].source_text == "Hi."
    assert (project.project.source_language, project.project.target_language) == ("en", "it")
    assert project.project.translation_model == "m"
    assert fakes.released == [True]                       # Whisper liberato prima
    kw = fakes.translation.started[0]
    assert (kw["source_lang"], kw["target_lang"], kw["subtitle_format"]) == ("en", "it", "film")
    assert project._segments_raw[0]["text"] == "Ciao."     # risultato ed editor tradotti


def test_auto_detecting_english_translates(project, fakes):
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "auto", "it")
    fakes.run_all(project)
    assert project.project.is_translated()
    assert fakes.translation.started[0]["source_lang"] == "en"


def test_auto_detecting_italian_does_not_translate(project, fakes):
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Ciao."}], "it")
    _start(project, fakes.tmp, "auto", "it")
    fakes.run_all(project)
    assert fakes.translation.started == [] and not project.project.is_translated()
    assert fakes.released == []


def test_cancel_translation_opens_transcribed_project_and_autosave_exists(project, fakes):
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "cancel"}
    statuses = []
    project.status_text.connect(statuses.append)
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert [s.text for s in project.project.subtitles] == ["Hi."]
    assert not project.project.is_translated()
    assert project.autosave_path().exists()
    assert any(s.startswith("Traduzione non fatta") for s in statuses)


def test_failed_translation_keeps_transcription(project, fakes):
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "fail"}
    statuses = []
    project.status_text.connect(statuses.append)
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert [s.text for s in project.project.subtitles] == ["Hi."]
    assert any("memoria finita" in s for s in statuses)


def test_llama_missing_keeps_transcription(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    monkeypatch.setattr(pjw, "llama_unavailable_reason",
                        lambda: "llama-cpp-python non installato")
    fakes.transcription(SEG, "en")
    statuses = []
    project.status_text.connect(statuses.append)
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert fakes.translation.started == []
    assert [s.text for s in project.project.subtitles] == ["Hi."]
    assert "Traduzione non fatta: llama-cpp-python non installato" in statuses


def test_download_is_asked_at_start_not_after(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    monkeypatch.setattr(pjw, "resolve_model", lambda custom="": None)
    monkeypatch.setattr(pjw, "enough_space", lambda path: True)
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or 0)
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    assert len(asked) == 1 and "modello di traduzione" in asked[0]   # già all'avvio
    fakes.run_all(project)
    assert len(asked) == 1                                         # nessuna seconda domanda
    assert fakes.translation.started == []                         # rifiutato: solo trascritto
    assert [s.text for s in project.project.subtitles] == ["Hi."]


def test_download_accepted_starts_translation_without_model_path(project, fakes,
                                                                 monkeypatch):
    import ui.project_widget as pjw
    monkeypatch.setattr(pjw, "resolve_model", lambda custom="": None)
    monkeypatch.setattr(pjw, "enough_space", lambda path: True)
    monkeypatch.setattr(project, "_ask_translation_download",
                        lambda config: "download")
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert fakes.translation.started[0]["model_path"] is None      # prima il download
    assert project.project.is_translated()


def test_no_question_when_languages_are_the_same(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    monkeypatch.setattr(pjw, "resolve_model", lambda custom="": None)
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or 0)
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Ciao."}], "it")
    _start(project, fakes.tmp, "it", "it")
    fakes.run_all(project)
    assert asked == []


def test_progress_shows_translation_phase_and_summary(fakes):
    from ui.progress_widget import ProgressWidget
    progress = ProgressWidget()
    progress.cfg_lbl.setText("large-v3  ·  Film")
    progress.start_translation([Subtitle(0, 1, "Hi.")], model_path=Path("m.gguf"),
                               subtitle_format="film", source_lang="en", target_lang="it",
                               glossary=())
    assert progress.phase_names()[-1] == "Traduzione in italiano"
    assert progress.cfg_lbl.text().endswith("en → it")
    fakes.run_all(SimpleNamespace(progress=progress))
    assert progress.phase_states()[-1] == "done"


def test_translation_speed_is_saved_for_the_model_used(project, fakes):
    from PySide6.QtCore import QSettings
    from core.translation_models import speed_key
    key = speed_key(fakes.tmp / "m.gguf")                 # una velocità per file di modello
    QSettings("VideoSRT", "v2").remove(key)
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert float(QSettings("VideoSRT", "v2").value(key)) >= 0


def test_home_estimate_starts_from_the_model_for_this_computer(project, monkeypatch):
    from PySide6.QtCore import QSettings
    from core import translation_models as tm
    monkeypatch.setitem(tm._ram_cache, "ram", 32 * 1024 ** 3)
    QSettings("VideoSRT", "v2").remove(tm.speed_key(None))
    assert project.home._translate_secs_per_cue() == \
        tm.MODELS["gemma-4-26B-A4B-it-Q4_0"]["secs_per_cue"]
    QSettings("VideoSRT", "v2").setValue(tm.speed_key(None), 2.5)
    assert project.home._translate_secs_per_cue() == 2.5   # poi la velocità misurata
    QSettings("VideoSRT", "v2").remove(tm.speed_key(None))


@pytest.mark.parametrize("ram_gib, name, size", [
    (8, "Gemma 4 E4B ", "4,6 GB"), (16, "Gemma 4 E4B (Q8)", "8,0 GB"),
    (32, "Gemma 4 26B", "14,6 GB"),
])
def test_download_question_names_the_model_for_this_computer(monkeypatch, ram_gib, name,
                                                             size):
    from core import translation_models as tm
    from ui.project_widget import translation_download_text
    monkeypatch.setitem(tm._ram_cache, "ram", ram_gib * 1024 ** 3)
    text = translation_download_text()
    assert name in text and f"circa {size}" in text


def test_transcription_only_with_automatic_is_remembered(project, fakes, monkeypatch):
    # Revisione finale: con "Automatica → Italiano" (i predefiniti) chi trascrive video
    # italiani riceveva la domanda dei 4,6 GB a ogni Avvia
    import ui.project_widget as pjw
    monkeypatch.setattr(pjw, "resolve_model", lambda custom="": None)
    asked = []

    def answer(box):
        # il risultato precedente (mai salvato) si scarta a ogni nuovo Avvia
        if "salvato" in box.text():
            return QMessageBox.Discard
        asked.append(box.text())
        return 0

    monkeypatch.setattr(QMessageBox, "exec", answer)
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Ciao."}], "it")
    _start(project, fakes.tmp, "auto", "it")
    fakes.run_all(project)
    assert len(asked) == 1                                    # "Solo trascrizione"
    _start(project, fakes.tmp, "auto", "it")
    fakes.run_all(project)
    assert len(asked) == 1                                    # non si richiede più
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")                    # lingua straniera scelta a mano
    fakes.run_all(project)
    assert len(asked) == 2                                    # lì si chiede ancora


def test_translation_after_transcription_is_running_and_can_be_stopped(project, fakes):
    # Prova vera del 2 dicembre: il secondo slot collegato a "finished" della trascrizione
    # ripuliva il thread della traduzione appena partita (UI ferma 3 s, Interrompi senza
    # effetto, chiusura del tab senza domanda)
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "wait"}
    _start(project, fakes.tmp, "en", "it")
    deadline = time.monotonic() + 5
    while not fakes.translation.started and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    t0 = time.monotonic()
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.005)
    assert time.monotonic() - t0 < 1.5                    # nessuna attesa bloccante
    assert project.progress.is_running()
    project.progress.request_stop()
    fakes.run_all(project)
    assert not project.progress.is_running()
    assert [s.text for s in project.project.subtitles] == ["Hi."]


def test_translation_percentage_survives_the_clock_tick(fakes):
    # Prova nell'app compilata: la percentuale restava a 0% per tutta la traduzione,
    # perché il timer da 1 s rimetteva quella (ferma) della trascrizione
    from ui.progress_widget import ProgressWidget
    progress = ProgressWidget()
    fakes.translation.plan = {"how": "half"}
    progress.start_translation([Subtitle(0, 1, "Hi.")], model_path=Path("m.gguf"),
                               subtitle_format="film", source_lang="en", target_lang="it")
    try:
        deadline = time.monotonic() + 3
        while progress.progress.value() != 500 and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.005)
        assert progress.progress.value() == 500
        progress._tick()                               # il secondo che passa
        assert progress.progress.value() == 500
    finally:
        progress.request_stop()
        fakes.run_all(SimpleNamespace(progress=progress))


class _FailingTranscription(_FakeTranscription):
    def run(self):
        self.failed.emit("Operation not permitted")


def test_failed_transcription_shows_a_home_button(fakes, monkeypatch):
    # Prova nell'app compilata: dopo un errore "Interrompi" ricolorato in "Torna alla Home"
    # appariva come un riquadro vuoto; ora è un pulsante a sé, sempre nello stile principale
    import ui.progress_widget as prw
    monkeypatch.setattr(prw, "TranscriptionWorker", _FailingTranscription)
    progress = prw.ProgressWidget()
    progress.show()
    clip = fakes.tmp / "clip.mp4"
    clip.write_bytes(b"x")
    progress.start(str(clip), {})
    fakes.run_all(SimpleNamespace(progress=progress))
    assert progress.home_btn.isVisible() and progress.home_btn.text() == "Torna alla Home"
    assert progress.home_btn.objectName() == "primary"
    assert not progress.stop_btn.isVisible()
    assert progress.stop_btn.objectName() == "danger"           # mai ricolorato
    back = []
    progress.transcription_cancelled.connect(lambda: back.append(True))
    progress.home_btn.click()
    assert back == [True]
    monkeypatch.setattr(prw, "TranscriptionWorker", _FakeTranscription)
    fakes.transcription(SEG, "en")
    progress.start(str(clip), {})                              # nuova trascrizione
    assert progress.stop_btn.isVisible() and not progress.home_btn.isVisible()
    fakes.run_all(SimpleNamespace(progress=progress))


def test_result_screen_says_translation_when_translated(project, fakes):
    # Prova nell'app compilata: dopo la traduzione la schermata finale diceva
    # "Trascrizione completata" e "Trascrizione originale, sola lettura"
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert project.result.title_lbl.text() == "Traduzione completata"
    assert project.result._prev_note.text() == "Traduzione, sola lettura"


def test_result_screen_says_transcription_when_not_translated(project, fakes):
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Ciao."}], "it")
    _start(project, fakes.tmp, "auto", "it")
    fakes.run_all(project)
    assert project.result.title_lbl.text() == "Trascrizione completata"
    assert project.result._prev_note.text() == "Trascrizione originale, sola lettura"


def test_home_button_is_not_covered_by_a_container_style(fakes):
    # Nell'app vera "Torna alla Home" era un riquadro vuoto: la colonna sinistra aveva
    # "background: transparent;" senza selettore, che in Qt vale anche per i figli e
    # toglieva lo sfondo al pulsante "primary"
    from ui.progress_widget import ProgressWidget
    progress = ProgressWidget()
    w = progress.home_btn.parentWidget()
    while w is not None and w is not progress:
        sheet = w.styleSheet().strip()
        assert not sheet or "{" in sheet, (w.objectName(), sheet)
        w = w.parentWidget()


# ── Revisione dei flussi (4 dicembre) ────────────────────────────────────────

def _answer(monkeypatch, button):
    """Le domande (QMessageBox) rispondono ``button``; ritorna i testi chiesti."""
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or button)
    return asked


def test_new_video_in_the_same_project_replaces_the_old_subtitles(project, fakes,
                                                                    monkeypatch):
    # Un secondo video aperto (o trascinato) nel progetto: alla fine l'Editor e la tab
    # Esportazione mostravano ancora i sottotitoli del primo, abbinati al nuovo video
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Primo video."}], "it")
    _start(project, fakes.tmp, "it", "it")
    fakes.run_all(project)
    project._on_open_editor()
    asked = _answer(monkeypatch, QMessageBox.Discard)
    second = fakes.tmp / "secondo.mp4"
    second.write_bytes(b"y" * 10)
    project.open_path(str(second))
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Secondo video."}], "it")
    project.home._on_file_selected(str(second))
    project._on_start_requested(str(second), project.home._get_settings())
    fakes.run_all(project)
    assert len(asked) == 1                         # il primo non era salvato: si chiede
    project.tab_bar.set_current(1)
    assert [s.text for s in project.workspace.get_subtitles()] == ["Secondo video."]
    project.tab_bar.set_current(2)
    assert [s.text for s in project.export_tab.current_subtitles()] == ["Secondo video."]


def test_new_video_is_not_started_if_the_question_is_cancelled(project, fakes, monkeypatch):
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Primo video."}], "it")
    _start(project, fakes.tmp, "it", "it")
    fakes.run_all(project)
    _answer(monkeypatch, QMessageBox.Cancel)
    second = fakes.tmp / "secondo.mp4"
    second.write_bytes(b"y" * 10)
    project.home._on_file_selected(str(second))
    project._on_start_requested(str(second), project.home._get_settings())
    assert not project.progress.is_running()
    assert [s["text"] for s in project._segments_raw] == ["Primo video."]


def test_closing_after_transcription_and_translation_asks_to_save(project, fakes,
                                                                  monkeypatch):
    # Chiudere subito dopo (senza aprire l'editor né esportare) buttava via minuti di
    # trascrizione e traduzione, autosave compreso, senza una domanda
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    asked = _answer(monkeypatch, QMessageBox.Cancel)
    assert project.can_close() is False and len(asked) == 1
    _answer(monkeypatch, QMessageBox.Discard)
    assert project.can_close() is True


def test_a_saved_result_closes_without_questions(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    monkeypatch.setattr(pjw, "ask_save_path", lambda *a, **k: str(fakes.tmp / "p.v2srt"))
    project.save_v2srt()
    asked = _answer(monkeypatch, QMessageBox.Cancel)
    assert project.can_close() is True and asked == []
    from core.v2srt_io import load_project
    saved, _ = load_project(str(fakes.tmp / "p.v2srt"))
    assert [s.text for s in saved.subtitles] == ["Ciao."]


def test_project_saved_from_the_export_tab_keeps_speaker_names(project, fakes, monkeypatch):
    import json
    import ui.project_widget as pjw
    from core.undo_commands import RenameSpeakerCommand
    fakes.transcription([{"start": 0.0, "end": 1.0, "text": "Ciao.", "speakers": ["1"]}],
                        "it")
    _start(project, fakes.tmp, "it", "it")
    fakes.run_all(project)
    project._on_open_editor()
    tl = project.workspace.timeline
    tl.undo_stack.push(RenameSpeakerCommand(tl.model, "1", "Nico"))
    out = fakes.tmp / "p.v2srt"
    monkeypatch.setattr(pjw, "ask_save_path", lambda *a, **k: str(out))
    project.tab_bar.set_current(2)
    project._on_tab_save_v2srt()
    assert json.loads(out.read_text(encoding="utf-8"))["speaker_names"] == {"1": "Nico"}


def test_resumed_translation_reuses_the_video_language(project, fakes, monkeypatch):
    # La lingua rilevata non restava nel progetto (né nell'autosave): rilanciando
    # "Traduci" si proponeva "Automatica", con un'altra chiave di cache, e le righe già
    # tradotte si rifacevano tutte
    from PySide6.QtWidgets import QInputDialog
    from core.v2srt_io import load_project
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "wait"}
    _start(project, fakes.tmp, "auto", "it")
    deadline = time.monotonic() + 5
    while not fakes.translation.started and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    autosaved, _ = load_project(str(project.autosave_path()))
    assert autosaved.source_language == "en"
    project.progress.request_stop()
    fakes.run_all(project)
    assert project.project.source_language == "en"
    project._on_open_editor()
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: pytest.fail("lingua già nota")))
    fakes.translation.plan = {"fn": lambda subs: [translated(s, "Ciao.") for s in subs]}
    project._on_translate_requested()
    fakes.run_all(project)
    assert fakes.translation.started[-1]["source_lang"] == "en"


def test_editor_translation_with_an_invalid_glossary_stays_in_the_editor(project, fakes,
                                                                         monkeypatch):
    # Restava la schermata di avanzamento con le tab bloccate e nessun lavoro in corso
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "")
    fakes.run_all(project)
    project._on_open_editor()
    project.home.glossary_edit.setText("x" * 150)
    monkeypatch.setattr(project, "_ask_source_language", lambda: "en")
    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warned.append(a[2]) or QMessageBox.Ok))
    project._on_translate_requested()
    assert warned and "Glossario" in warned[0]
    assert fakes.translation.started == [] and not project.progress.is_running()
    assert project.is_editor_current() and project.tab_bar.is_unlocked()


@pytest.mark.parametrize("cached, saved", [(0.0, True), (0.4, True), (0.8, False),
                                           (1.0, False)])
def test_speed_is_not_learned_from_a_translation_done_from_the_cache(project, fakes,
                                                                     cached, saved):
    # Una traduzione ripresa (quasi tutta in cache) salvava una velocità irreale e la
    # stima della Home diventava troppo ottimista
    from PySide6.QtCore import QSettings
    from core.translation_models import speed_key
    key = speed_key(fakes.tmp / "m.gguf")
    QSettings("VideoSRT", "v2").setValue(key, 99.0)
    fakes.translation.plan = {"fn": lambda subs: [translated(s, "Ciao.") for s in subs],
                              "cached": cached}
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert project.project.is_translated()
    value = float(QSettings("VideoSRT", "v2").value(key))
    assert (value != 99.0) is saved
    QSettings("VideoSRT", "v2").remove(key)


def test_speed_counts_only_the_subtitles_the_model_translated(fakes):
    from ui.progress_widget import translation_speed
    assert translation_speed(10.0, 10, 0.0) == 1.0
    assert translation_speed(10.0, 10, 0.5) == 2.0        # 5 tradotti in 10 s
    assert translation_speed(10.0, 10, 0.6) is None       # troppo poco per misurare
    assert translation_speed(10.0, 0, 0.0) is None


# ── Un solo lavoro pesante alla volta fra i progetti ─────────────────────────
# Su un Mac da 8 GB due modelli di traduzione (o Whisper e Gemma) non stanno insieme: chi
# traduce aspetta che gli altri progetti abbiano finito, e nessuna trascrizione parte
# mentre un altro progetto traduce.

def _translate(progress):
    progress.start_translation([Subtitle(0, 1, "Hi.")], model_path=Path("m.gguf"),
                               subtitle_format="film", source_lang="en", target_lang="it")


def _pump(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    return cond()


def _settle(rounds=20):
    for _ in range(rounds):
        QApplication.processEvents()
        time.sleep(0.005)


class _WaitingTranscription(_FakeTranscription):
    """Trascrizione che gira finché non la si ferma (poi finisce normalmente)."""
    started = []

    def __init__(self, params):
        super().__init__(params)
        self._stop = threading.Event()
        _WaitingTranscription.started.append(params)

    def request_cancel(self):
        self._stop.set()

    def run(self):
        self._stop.wait(5)
        self.finished.emit([{"start": 0.0, "end": 1.0, "text": "Hi."}])


def test_a_second_translation_waits_for_the_first(fakes):
    from ui.progress_widget import ProgressWidget
    a, b = ProgressWidget(), ProgressWidget()
    fakes.translation.plan = {"how": "wait"}
    _translate(a)
    assert _pump(lambda: len(fakes.translation.started) == 1)
    _translate(b)
    _settle()
    assert len(fakes.translation.started) == 1               # B non carica un altro modello
    assert b.is_running() and "attesa" in b.title_lbl.text().lower()
    fakes.translation.plan = {"fn": lambda subs: [translated(s, "Ciao.") for s in subs]}
    done = []
    b.translation_done.connect(done.append)
    a.request_stop()
    assert _pump(lambda: bool(done))                         # finita A, parte B da sola
    assert len(fakes.translation.started) == 2
    assert not a.is_running() and not b.is_running()


def test_translation_waits_for_a_transcription_in_another_project(fakes, monkeypatch):
    import ui.progress_widget as prw
    monkeypatch.setattr(prw, "TranscriptionWorker", _WaitingTranscription)
    _WaitingTranscription.started = []
    a, b = prw.ProgressWidget(), prw.ProgressWidget()
    clip = fakes.tmp / "clip.mp4"
    clip.write_bytes(b"x")
    a.start(str(clip), {})
    assert _pump(lambda: bool(_WaitingTranscription.started))
    _translate(b)
    _settle()
    assert fakes.translation.started == [] and fakes.released == []   # Whisper ancora in uso
    a.request_stop()
    assert _pump(lambda: bool(fakes.translation.started))
    assert fakes.released == [True]                  # Whisper liberato quando parte davvero
    _pump(lambda: not b.is_running())


def test_transcription_waits_while_another_project_translates(fakes, monkeypatch):
    import ui.progress_widget as prw
    monkeypatch.setattr(prw, "TranscriptionWorker", _WaitingTranscription)
    _WaitingTranscription.started = []
    a, b = prw.ProgressWidget(), prw.ProgressWidget()
    fakes.translation.plan = {"how": "wait"}
    _translate(a)
    assert _pump(lambda: len(fakes.translation.started) == 1)
    clip = fakes.tmp / "clip.mp4"
    clip.write_bytes(b"x")
    b.start(str(clip), {})
    _settle()
    assert _WaitingTranscription.started == [] and b.is_running()
    a.request_stop()
    assert _pump(lambda: bool(_WaitingTranscription.started))
    b.request_stop()
    _pump(lambda: not b.is_running())


def test_two_transcriptions_can_still_run_together(fakes, monkeypatch):
    import ui.progress_widget as prw
    monkeypatch.setattr(prw, "TranscriptionWorker", _WaitingTranscription)
    _WaitingTranscription.started = []
    a, b = prw.ProgressWidget(), prw.ProgressWidget()
    clip = fakes.tmp / "clip.mp4"
    clip.write_bytes(b"x")
    a.start(str(clip), {})
    b.start(str(clip), {})
    assert _pump(lambda: len(_WaitingTranscription.started) == 2)
    a.request_stop()
    b.request_stop()
    _pump(lambda: not a.is_running() and not b.is_running())


def test_a_waiting_translation_can_be_cancelled(fakes):
    from ui.progress_widget import ProgressWidget
    a, b = ProgressWidget(), ProgressWidget()
    fakes.translation.plan = {"how": "wait"}
    _translate(a)
    assert _pump(lambda: len(fakes.translation.started) == 1)
    _translate(b)
    cancelled = []
    b.translation_cancelled.connect(lambda: cancelled.append(True))
    b.request_stop()
    assert cancelled == [True] and not b.is_running()
    a.request_stop()
    _pump(lambda: not a.is_running())
    _settle()
    assert len(fakes.translation.started) == 1              # B annullata non riparte


def test_closing_a_waiting_project_drops_it_from_the_queue(fakes):
    from ui.progress_widget import ProgressWidget
    a, b = ProgressWidget(), ProgressWidget()
    fakes.translation.plan = {"how": "wait"}
    _translate(a)
    assert _pump(lambda: len(fakes.translation.started) == 1)
    _translate(b)
    b.detach_and_stop()
    a.request_stop()
    _pump(lambda: not a.is_running())
    _settle()
    assert len(fakes.translation.started) == 1


def test_downloading_the_translation_model_does_not_hold_the_queue(fakes, monkeypatch):
    """Il download del modello (4,6 GB, minuti) non occupa memoria: intanto le trascrizioni
    degli altri progetti partono e Whisper resta caricato; poi la traduzione aspetta il
    suo turno come sempre."""
    import ui.progress_widget as prw
    monkeypatch.setattr(prw, "TranscriptionWorker", _WaitingTranscription)
    _WaitingTranscription.started = []
    a, b = prw.ProgressWidget(), prw.ProgressWidget()
    fakes.translation.plan = {"fn": lambda subs: [translated(s, "Ciao.") for s in subs],
                              "download": "wait"}
    a.start_translation([Subtitle(0, 1, "Hi.")], model_path=None, subtitle_format="film",
                        source_lang="en", target_lang="it")
    assert _pump(lambda: len(fakes.translation.started) == 1)
    clip = fakes.tmp / "clip.mp4"
    clip.write_bytes(b"x")
    b.start(str(clip), {})
    assert _pump(lambda: bool(_WaitingTranscription.started))     # B non aspetta il download
    assert fakes.released == []
    done = []
    a.translation_done.connect(done.append)
    fakes.translation.gate.set()                                  # download finito
    _settle()
    assert len(fakes.translation.started) == 1 and not done       # aspetta la trascrizione
    b.request_stop()
    assert _pump(lambda: bool(done))
    assert fakes.translation.started[1]["model_path"] == Path("scaricato.gguf")
    assert fakes.released == [True]
    _pump(lambda: not a.is_running() and not b.is_running())


def test_translation_waits_while_another_copy_of_the_app_translates(fakes, monkeypatch,
                                                                     isolated_work_locks):
    """Due copie dell'app (su Windows ogni avvio è un processo nuovo): la coda vale anche
    fra loro, e la traduzione parte da sola quando l'altra copia ha finito."""
    import ui.progress_widget as prw
    from core.work_locks import TRANSLATION_LOCK
    from tests.test_work_locks import other_copy_holding
    monkeypatch.setattr(prw, "POLL_MS", 20)
    a = prw.ProgressWidget()
    done = []
    a.translation_done.connect(done.append)
    with other_copy_holding(isolated_work_locks / TRANSLATION_LOCK):
        _translate(a)
        _settle(30)
        assert fakes.translation.started == [] and fakes.released == []
        assert "attesa" in a.title_lbl.text().lower()
    assert _pump(lambda: bool(done))
    assert fakes.released == [True]


def test_transcription_waits_while_another_copy_of_the_app_translates(fakes, monkeypatch,
                                                                       isolated_work_locks):
    import ui.progress_widget as prw
    from core.work_locks import TRANSLATION_LOCK
    from tests.test_work_locks import other_copy_holding
    monkeypatch.setattr(prw, "POLL_MS", 20)
    monkeypatch.setattr(prw, "TranscriptionWorker", _WaitingTranscription)
    _WaitingTranscription.started = []
    a = prw.ProgressWidget()
    clip = fakes.tmp / "clip.mp4"
    clip.write_bytes(b"x")
    with other_copy_holding(isolated_work_locks / TRANSLATION_LOCK):
        a.start(str(clip), {})
        _settle(30)
        assert _WaitingTranscription.started == []
    assert _pump(lambda: bool(_WaitingTranscription.started))
    a.request_stop()
    _pump(lambda: not a.is_running())


# ── Avvisi sullo schermo, non solo nella barra di stato ───────────────────────

def _notice(pw) -> str:
    r = pw.result
    return r.badge_lbl.text() if r.badge_frame.isVisibleTo(r) else ""


def test_translation_not_done_is_said_on_the_result_screen(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    monkeypatch.setattr(pjw, "llama_unavailable_reason",
                        lambda: "llama-cpp-python non installato")
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert "Traduzione non fatta: llama-cpp-python non installato" in _notice(project)


def test_failed_translation_is_said_on_the_result_screen(project, fakes):
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "fail"}
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert "memoria finita" in _notice(project)


def test_next_result_drops_the_old_notice(project, fakes, monkeypatch):
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "fail"}
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    _answer(monkeypatch, QMessageBox.Discard)
    fakes.translation.plan = {"fn": lambda subs: [translated(s, "Ciao.") for s in subs]}
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    assert project.project.is_translated()
    assert _notice(project) == ""


# ── Chiusura durante la traduzione ────────────────────────────────────────────

def test_closing_during_translation_speaks_of_translation(project, fakes, monkeypatch):
    fakes.transcription(SEG, "en")
    fakes.translation.plan = {"how": "wait"}
    _start(project, fakes.tmp, "en", "it")
    deadline = time.monotonic() + 5
    while not fakes.translation.started and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda parent, title, text, *a: asked.append(
                            (title, text)) or QMessageBox.No))
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda parent, title, text, *a: asked.append(
                            (title, text)) or QMessageBox.Ok))
    assert project.can_close() is False
    project.open_path(str(fakes.tmp / "altro.srt"))
    assert len(asked) == 2
    for title, text in asked:
        assert "traduzione" in (title + text).lower()
        assert "trascrizione" not in (title + text).lower()
    project.progress.request_stop()
    fakes.run_all(project)


# ── Un'esportazione non è un salvataggio del progetto ─────────────────────────

def test_exporting_an_srt_still_asks_to_save_the_project(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    monkeypatch.setattr(pjw, "ask_save_path", lambda *a, **k: str(fakes.tmp / "s.srt"))
    project._save_as(project._editor_subtitles(), ".srt")
    assert (fakes.tmp / "s.srt").exists()
    assert project.autosave_path().exists()
    asked = _answer(monkeypatch, QMessageBox.Cancel)
    assert project.can_close() is False and len(asked) == 1


# ── Lingua nella tab Esportazione ─────────────────────────────────────────────

def test_export_tab_original_srt_and_project_stays_translated(project, fakes, monkeypatch):
    import ui.project_widget as pjw
    from core.language_versions import ORIGINAL
    from core.v2srt_io import load_project
    fakes.transcription(SEG, "en")
    _start(project, fakes.tmp, "en", "it")
    fakes.run_all(project)
    project.tab_bar.set_current(2)
    project._refresh_export_tab()
    row = project.export_tab._panel.language_row
    row.combo.setCurrentIndex(row.combo.findData(ORIGINAL))
    out = {"path": ""}
    monkeypatch.setattr(pjw, "ask_save_path", lambda *a, **k: out["path"])
    out["path"] = str(fakes.tmp / "orig.srt")
    project._on_tab_export_srt()
    assert "Hi." in (fakes.tmp / "orig.srt").read_text(encoding="utf-8")
    out["path"] = str(fakes.tmp / "p.v2srt")
    project._on_tab_save_v2srt()
    saved, _ = load_project(out["path"])
    assert [(s.text, s.source_text) for s in saved.subtitles] == [("Ciao.", "Hi.")]
