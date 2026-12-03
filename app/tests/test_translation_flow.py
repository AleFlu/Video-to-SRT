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
    plan = {}
    started = []

    def __init__(self, subs, **kw):
        super().__init__()
        self._subs = subs
        self.kw = kw
        self._stop = threading.Event()
        _FakeTranslation.started.append(kw)

    def request_cancel(self):
        self._stop.set()

    def run(self):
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
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or 0)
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
