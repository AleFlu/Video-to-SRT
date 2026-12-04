"""
project_widget.py — ProjectWidget: contenitore isolato di un singolo progetto.

Racchiude TUTTA la logica che prima viveva in MainWindow per un progetto:
  - TabBar interna (Trascrizione | Editor)
  - TranscriptionTab (Home / Progress / Result)
  - EditorTab (Placeholder / Workspace)
  - Stato: _segments_raw, _source_path, project, worker inline
  - Autosave su file dedicato (<app_cache_dir>/autosave_<pid>_<n>.v2srt): il pid
    del processo nel nome evita che due istanze dell'app si sovrascrivano o si
    cancellino a vicenda i file; un QLockFile per processo dice se il proprietario
    è ancora vivo (vedi autosave_in_use).

API verso MainWindow:
  - title_changed(str)        → MainWindow aggiorna la tab del progetto
  - modified_changed(bool)    → MainWindow aggiorna il badge ● nella ProjectTabBar
  - status_text(str)          → MainWindow aggiorna la status bar

Il ProjectWidget NON conosce la ProjectTabBar né la MainWindow; comunica
solo tramite segnali.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from PySide6.QtCore import Qt, QLockFile, QSettings, QTimer, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QStackedWidget, QMessageBox, QFileDialog, QInputDialog,
)

import platform_support
from core import export_formats
from core.burn_in import BurnInWorker
from core.subtitle_model import SubtitleProject
from core.transcription_config import AUTO_LANGUAGE, TranscriptionConfig, project_summary
from core.translation_models import (
    CUSTOM_PATH_SETTINGS_KEY, cached_path, current_key, current_model, enough_space,
    llama_unavailable_reason, resolve_model)
from core.undo_commands import CaptionStyleCommand, ReplaceSubtitlesCommand
from core.whisper_models import hub_cache_dir
from core.v2srt_io import load_project, is_v2srt, save_project, EXTENSION as V2SRT_EXT
from core import subtitle_render
from core.word_timing import word_spans
from ui.home_widget import HomeWidget
from ui.progress_widget import ProgressWidget
from ui.result_widget import ResultWidget
from ui.tab_bar import TabBar
from ui.editor_tab import EditorTab
from ui.export_dialogs import ask_save_path
from ui.export_panel import ExportPanel
from ui.export_tab import ExportTab
from ui.prefs import add_recent, write_config

logger = logging.getLogger(__name__)

# ── Autosave per processo ──────────────────────────────────────────────────────

_AUTOSAVE_RE = re.compile(r"^autosave_(?:(\d+)_)?(\d+)\.v2srt$")
_session_lock: QLockFile | None = None


def _lock_path(pid: int) -> Path:
    return platform_support.app_cache_dir() / f"session_{pid}.lock"


def _ensure_session_lock() -> None:
    """Crea (una volta) il lock di sessione di questo processo nella cartella cache."""
    global _session_lock
    path = _lock_path(os.getpid())
    if _session_lock is not None and Path(_session_lock.fileName()) == path:
        return
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)   # un processo vivo non diventa mai "stale" per età
    if lock.tryLock(0):
        _session_lock = lock
    else:
        logger.warning("Lock di sessione non acquisito: %s", path)


def translation_download_text() -> str:
    """Testo della domanda di download: il modello giusto per la memoria di questo
    computer (``core.translation_models.current_model``) e quanto pesa."""
    info = current_model()
    gb = f"{int(info['bytes']) / 1e9:.1f}".replace(".", ",")
    return (f"{info['name']} (Google, licenza {info['license']}), da Hugging Face: circa "
            f"{gb} GB, si scarica una volta sola e la traduzione resta sul computer. Il "
            "download parte dopo la trascrizione.")


def autosave_name(project_number: int) -> str:
    return f"autosave_{os.getpid()}_{project_number}.v2srt"


def autosave_in_use(path: Path) -> bool:
    """
    True se l'autosave appartiene a un'altra istanza dell'app ancora in esecuzione
    (da non ripristinare né cancellare). I nomi storici senza pid sono liberi.
    """
    m = _AUTOSAVE_RE.match(Path(path).name)
    if not m or not m.group(1):
        return False
    pid = int(m.group(1))
    if pid == os.getpid():
        return True
    lock_file = path.parent / f"session_{pid}.lock"
    if not lock_file.exists():
        return False
    probe = QLockFile(str(lock_file))
    probe.setStaleLockTime(0)
    if probe.tryLock(0):
        # il proprietario non c'è più (QLockFile verifica il pid): lock orfano
        probe.unlock()
        return False
    return True

# Sotto-stati TranscriptionTab
_TRANS_DROP     = 0
_TRANS_PROGRESS = 1
_TRANS_RESULT   = 2

# Indici tab interna
# "Solo trascrizione" scelto con lingua del video Automatica: la domanda non si ripete
_DECLINED_AUTO_KEY = "translation/declined_automatic"

_TAB_TRANSCRIPTION = 0
_TAB_EDITOR        = 1
_TAB_EXPORT        = 2


class ProjectWidget(QWidget):
    """
    Widget isolato per un singolo progetto.
    Contiene tutto lo stato e la logica che prima era in MainWindow.
    """

    # Segnali verso MainWindow / ProjectTabBar
    title_changed    = Signal(str)    # titolo suggerito per la tab
    modified_changed = Signal(bool)   # True = badge ● sulla tab progetto
    status_text      = Signal(str)    # messaggio per la status bar

    def __init__(self, project_number: int, ffmpeg_ok: bool, model_ok: bool,
                 parent=None):
        super().__init__(parent)

        self._project_number = project_number
        self._title = f"Progetto {project_number}"
        # Ultimo messaggio di stato emesso (la MainWindow lo ripristina al cambio tab)
        self.last_status: str = "Pronto"

        self._ffmpeg_ok = ffmpeg_ok
        self._model_ok  = model_ok

        # ── Stato condiviso ──────────────────────────────────────────────────
        self._segments_raw: list = []     # INV1: MAI modificati dall'editor
        self._source_path: str  = ""
        self.project = SubtitleProject()
        self._editor_loaded: bool = False
        # Risultato (trascrizione o traduzione) mai salvato né esportato: chiudere o
        # trascrivere un altro video lo chiede, come le modifiche dell'editor
        self._unsaved_result: bool = False
        # Lingua del video (scelta o rilevata) dell'ultima trascrizione
        self._video_language: str = ""
        self._burn_worker = None          # esportazione del video con i sottotitoli
        self._burn_dialog = None

        # Export panel (finestra di dialogo figlia del progetto: chiusa con il progetto)
        self._export_panel = ExportPanel(get_project_callable=self._current_project,
                                         parent=self)
        self._export_panel.setWindowFlags(Qt.Dialog | Qt.WindowCloseButtonHint)
        self._export_panel.exported.connect(self._on_exported)

        # ── UI ───────────────────────────────────────────────────────────────
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Tab bar interna (Trascrizione | Editor)
        self.tab_bar = TabBar()
        root.addWidget(self.tab_bar)

        # Stack principale: TranscriptionTab | EditorTab
        self._main_stack = QStackedWidget()
        root.addWidget(self._main_stack, 1)

        # TranscriptionTab
        self._trans_stack = QStackedWidget()
        self.home     = HomeWidget()
        self.progress = ProgressWidget()
        self.result   = ResultWidget()
        self._trans_stack.addWidget(self.home)      # 0 Drop
        self._trans_stack.addWidget(self.progress)  # 1 Progress
        self._trans_stack.addWidget(self.result)    # 2 Result
        self._main_stack.addWidget(self._trans_stack)  # tab 0

        # EditorTab
        self.editor_tab = EditorTab()
        self._main_stack.addWidget(self.editor_tab)    # tab 1

        self.workspace = self.editor_tab.workspace
        self.inspector = self.workspace.inspector

        # ExportTab
        self.export_tab = ExportTab()
        self._main_stack.addWidget(self.export_tab)    # tab 2

        # ── Stato iniziale ───────────────────────────────────────────────────
        self._translation_from_editor = False   # traduzione chiesta dall'editor in corso
        self.home.set_deps_status(ffmpeg_ok, model_ok)
        self._go_drop()
        self.tab_bar.set_current(_TAB_TRANSCRIPTION)
        self._main_stack.setCurrentIndex(_TAB_TRANSCRIPTION)

        self._wire()

        # ── Autosave ─────────────────────────────────────────────────────────
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(120_000)   # 2 minuti
        self._autosave_timer.timeout.connect(self._autosave)
        self._autosave_timer.start()

    # ── Wiring ────────────────────────────────────────────────────────────────

    def _wire(self):
        self.tab_bar.tab_changed.connect(self._on_tab_changed)

        self.home.start_requested.connect(self._on_start_requested)
        self.home.open_requested.connect(self.open_path)

        self.progress.transcription_done.connect(self._on_transcription_done)
        self.progress.transcription_cancelled.connect(self._go_drop)
        self.progress.transcription_failed.connect(self._on_transcription_failed)
        self.progress.translation_done.connect(self._on_translation_done)
        self.progress.translation_cancelled.connect(self._on_translation_cancelled)
        self.progress.translation_failed.connect(self._on_translation_failed)

        self.result.export_requested.connect(self.do_export)
        self.result.open_editor_requested.connect(self._on_open_editor)
        self.result.new_requested.connect(self._on_new_transcription_from_result)

        self.editor_tab.go_transcription_requested.connect(
            lambda: self.tab_bar.set_current(_TAB_TRANSCRIPTION)
        )
        self.editor_tab.import_requested.connect(self.open_path)
        self.workspace.import_requested.connect(self.open_path)
        self.workspace.timeline.translate_requested.connect(self._on_translate_requested)

        self.workspace.subtitles_changed.connect(self._on_subtitles_changed)
        self.workspace.export_requested.connect(self.do_export)
        self.workspace.status_text.connect(self.status_text)

        # Le scorciatoie (Ctrl+E, Ctrl+S, Ctrl+Shift+S…) sono azioni di menu della
        # MainWindow che chiamano i metodi pubblici del progetto attivo: registrarle
        # anche qui (una copia per progetto) le renderebbe ambigue.

        # Formati alternativi dalla timeline
        tl = self.workspace.timeline
        tl.act_export_vtt.triggered.connect(self._on_tl_export_vtt)
        tl.act_export_txt.triggered.connect(self._on_tl_export_txt)
        tl.act_export_ass.triggered.connect(self._on_tl_export_ass)
        tl.act_export_v2srt.triggered.connect(self.save_v2srt)

        # ExportTab: bottoni esportazione — usa i sub dell'ExportTab (già pronti in refresh())
        self.export_tab.export_srt_requested.connect(self._on_tab_export_srt)
        self.export_tab.export_vtt_requested.connect(self._on_tab_export_vtt)
        self.export_tab.export_txt_requested.connect(self._on_tab_export_txt)
        self.export_tab.export_ass_requested.connect(self._on_tab_export_ass)
        self.export_tab.save_v2srt_requested.connect(self._on_tab_save_v2srt)
        self.export_tab.export_video_requested.connect(self._on_tab_export_video)
        self.export_tab.caption_style_changed.connect(self._on_caption_style_chosen)

    # ── Tab switching ──────────────────────────────────────────────────────────

    def title(self) -> str:
        """Titolo corrente del progetto (quello mostrato nella tab)."""
        return self._title

    def pause_playback(self) -> None:
        """Mette in pausa la riproduzione dell'anteprima (senza mai riprenderla da sola)."""
        player = self.workspace.preview.player
        if player.is_playing():
            player.pause()

    def _on_tab_changed(self, index: int):
        if index != _TAB_EDITOR:
            self.pause_playback()
        self._main_stack.setCurrentIndex(index)
        if index == _TAB_EDITOR:
            if self.workspace.get_subtitles():
                # Sub già nell'editor
                self.editor_tab.show_workspace()
            elif self._segments_raw and not self._editor_loaded:
                # Trascrizione completata ma editor non ancora aperto:
                # caricali automaticamente quando l'utente clicca la tab
                if self._load_raw_into_editor():
                    self.editor_tab.show_workspace()
                else:
                    self.editor_tab.show_placeholder()
            else:
                # Nessun sub da nessuna parte → placeholder
                self.editor_tab.show_placeholder()
        elif index == _TAB_TRANSCRIPTION:
            self._refresh_modified_badge()
        elif index == _TAB_EXPORT:
            self._refresh_export_tab()

    # ── Sotto-stati TranscriptionTab ───────────────────────────────────────────

    def _go_drop(self):
        self.home.reset()
        self._trans_stack.setCurrentIndex(_TRANS_DROP)
        self.status_text.emit("Pronto")
        self._set_title(self._title)   # title invariato

    def _go_progress(self):
        self._trans_stack.setCurrentIndex(_TRANS_PROGRESS)

    def _go_result(self):
        self._trans_stack.setCurrentIndex(_TRANS_RESULT)

    # ── Flusso trascrizione ────────────────────────────────────────────────────

    def _confirm_model_download(self, model_size: str) -> bool:
        """True se il modello c'è già o se l'utente accetta di scaricarlo adesso."""
        from core.whisper_models import MODELS
        from engine import is_model_available
        if not model_size or is_model_available(model_size):
            return True
        gb = f"{MODELS[model_size]['download_gb']:.1f}".replace(".", ",")
        answer = QMessageBox.question(
            self, "Scaricare il modello?",
            f"Il modello {model_size} non è ancora su questo computer: va scaricato una "
            f"volta sola (circa {gb} GB, serve internet).\n\n"
            "Il download parte con la trascrizione e si vede l'avanzamento; se lo "
            "interrompi riprende da dove si era fermato.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        return answer == QMessageBox.Yes

    def _ask_translation_download(self, config: TranscriptionConfig) -> str:
        """Domanda all'avvio quando il modello di traduzione manca: "download", "file"
        (un .gguf scelto a mano) oppure "no" (solo trascrizione)."""
        need = ("Se il video non è in italiano serve il modello di traduzione"
                if config.language == AUTO_LANGUAGE else "Serve il modello di traduzione")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Scaricare il modello di traduzione?")
        box.setText(f"{need}.")
        box.setInformativeText(translation_download_text())
        download = box.addButton("Scarica", QMessageBox.AcceptRole)
        choose = box.addButton("Scegli file .gguf…", QMessageBox.ActionRole)
        box.addButton("Solo trascrizione", QMessageBox.RejectRole)
        box.setDefaultButton(download)
        box.exec()
        clicked = box.clickedButton()
        if clicked is download:
            return "download"
        if clicked is choose:
            return "file"
        return "no"

    def _confirm_translation_download(self, config: TranscriptionConfig) -> bool:
        """All'avvio, prima della trascrizione: True se la traduzione, quando servirà, si
        potrà fare (modello presente, download accettato o file scelto). Con False la
        trascrizione parte lo stesso e il progetto resta nella lingua del video."""
        self._translation_model = None
        self._translation_download = False
        self._translation_declined = ""
        target = config.target_language
        if not target or config.language == target or llama_unavailable_reason():
            return True                  # niente da chiedere (llama mancante: lo si dice dopo)
        settings = QSettings("VideoSRT", "v2")
        custom = settings.value(CUSTOM_PATH_SETTINGS_KEY, "")
        path = resolve_model(custom if isinstance(custom, str) else "")
        if path is not None:
            self._translation_model = path
            return True
        automatic = config.language == AUTO_LANGUAGE
        if automatic and settings.value(_DECLINED_AUTO_KEY, False, type=bool):
            # "Solo trascrizione" già scelto con Automatica: non si richiede a ogni Avvia
            # (con una lingua straniera scelta a mano sì)
            self._translation_declined = "modello di traduzione non scaricato"
            return False
        answer = self._ask_translation_download(config)
        if answer == "file":
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Modello di traduzione", str(Path.home()), "Modello GGUF (*.gguf)")
            path = resolve_model(chosen) if chosen else None
            if path is not None and path.suffix.lower() == ".gguf":
                settings.setValue(CUSTOM_PATH_SETTINGS_KEY, str(path))
                self._translation_model = path
                return True
            self._translation_declined = "nessun file .gguf scelto"
            return False
        if answer == "download":
            if not enough_space(hub_cache_dir()):
                QMessageBox.warning(
                    self, "Spazio insufficiente",
                    "Sul disco non c'è posto per il modello di traduzione: si fa solo la "
                    "trascrizione.")
                self._translation_declined = "spazio insufficiente per il modello"
                return False
            self._translation_download = True
            return True
        if automatic:
            settings.setValue(_DECLINED_AUTO_KEY, True)
        self._translation_declined = "modello di traduzione non scaricato"
        return False

    def _on_start_requested(self, source_path: str, settings: dict):
        if not self._confirm_model_download(settings.get("model_size", "")):
            return
        if not self._clear_for_new_transcription():
            return
        # Configurazione completa (parametri avanzati inclusi), ricordata come ultima usata
        config = self.home.current_config()
        self._confirm_translation_download(config)
        write_config(QSettings("VideoSRT", "v2"), config, self.home.config_name())
        self._pending_config = config
        self._go_progress()
        self._set_title(Path(source_path).stem)
        self.status_text.emit("Trascrizione in corso…")
        self.progress.start(source_path, settings, config=config)

    def _clear_for_new_transcription(self) -> bool:
        """Un video nuovo nel progetto: il lavoro di prima (modifiche o risultato non
        salvato) si salva o si scarta, poi editor e risultato si svuotano, così alla fine
        non restano i sottotitoli del video precedente. False = annullato."""
        if not (self._segments_raw or self.workspace.get_subtitles()):
            return True
        if not self.confirm_discard_changes():
            return False
        self._reset_project()
        self._lock_tabs()
        return True

    def _on_transcription_done(self, segments: list, source_path: str):
        detected = self.progress.detected_language()
        config = getattr(self, "_pending_config", None) or TranscriptionConfig()
        self._video_language = config.whisper_language or detected or ""
        if self._maybe_translate(segments, source_path, detected):
            return
        note = getattr(self, "_translation_note", "")
        self._show_transcribed(segments, source_path, note=note)
        if note:
            self.status_text.emit(note)

    def _install_transcribed(self, segments: list, source_path: str) -> None:
        """Il progetto con i sottotitoli trascritti (prima di un'eventuale traduzione)."""
        self.project.load_from_segments(segments, source_path)
        config = getattr(self, "_pending_config", None) or TranscriptionConfig()
        self.project.subtitle_format = config.readability.subtitle_format
        self.project.speakers_setting = config.speakers
        # La lingua del video resta nel progetto (e nell'autosave): "Traduci" la riusa e
        # ritrova in cache le righe già tradotte (dopo un annullamento o un crash)
        self.project.source_language = self._video_language
        self.project.target_language = ""
        self.project.translation_model = ""

    def _maybe_translate(self, segments: list, source_path: str, detected: str) -> bool:
        """Se serve la traduzione la fa partire e restituisce True: il progetto
        trascritto si salva subito nell'autosave; Whisper lascia la memoria al modello
        di traduzione quando questa parte davvero (``ProgressWidget``). False = si apre il progetto trascritto (``_translation_note`` dice
        perché la traduzione non c'è, se serviva)."""
        self._translation_note = ""
        config = getattr(self, "_pending_config", None) or TranscriptionConfig()
        if not config.needs_translation(detected):
            return False
        reason = llama_unavailable_reason() or getattr(self, "_translation_declined", "")
        model = getattr(self, "_translation_model", None)
        if not reason and model is None and not getattr(self, "_translation_download", False):
            reason = "modello di traduzione non scaricato"
        if reason:
            self._translation_note = f"Traduzione non fatta: {reason}"
            return False
        self._install_transcribed(segments, source_path)
        self._translation_source = (segments, source_path)
        self._write_autosave_now()
        source_lang = config.whisper_language or detected
        self._translation_langs = (source_lang, config.target_language)
        self.status_text.emit("Traduzione in corso…")
        self.progress.start_translation(
            list(self.project.subtitles), model_path=model,
            subtitle_format=config.readability.subtitle_format, source_lang=source_lang,
            target_lang=config.target_language, glossary=config.decoding.glossary)
        return True

    def _set_translation_fields(self) -> None:
        source_lang, target_lang = self._translation_langs
        model = (self.progress.translation_model_path() or self._translation_model
                 or cached_path())
        self.project.source_language = source_lang
        self.project.target_language = target_lang
        self.project.translation_model = Path(model).stem if model else current_key()

    def _on_translation_done(self, subs: list) -> None:
        if self._translation_from_editor:
            self._finish_editor_translation(subs)
            return
        segments, source_path = self._translation_source
        self._show_transcribed([s.to_dict() for s in subs], source_path, translated=True)
        self._set_translation_fields()
        self._refresh_project_info()
        self._write_autosave_now()
        self.status_text.emit(f"{len(subs)} sottotitoli · Traduzione completata")

    def _on_translation_cancelled(self) -> None:
        self._on_translation_stopped("annullata")

    def _on_translation_failed(self, err: str) -> None:
        from_editor = self._translation_from_editor
        self._on_translation_stopped(err)
        if from_editor:
            QMessageBox.warning(self, "Traduzione non riuscita", f"Traduzione non fatta: {err}")

    def _on_translation_stopped(self, reason: str) -> None:
        """Traduzione annullata o fallita: si apre il progetto trascritto, mai vuoto, col
        motivo sopra l'anteprima (dall'editor: si torna all'editor com'era)."""
        note = f"Traduzione non fatta: {reason}"
        if self._translation_from_editor:
            self._translation_from_editor = False
            self._back_to_editor()
        else:
            segments, source_path = self._translation_source
            self._show_transcribed(segments, source_path, note=note)
        self.status_text.emit(note)

    # ── Traduzione chiesta dall'editor (SRT importato, progetto non tradotto) ──

    _SOURCE_CHOICES = (("Automatica", "auto"), ("Inglese", "en"), ("Spagnolo", "es"),
                       ("Francese", "fr"), ("Tedesco", "de"))

    def _ask_source_language(self) -> str:
        """Lingua dell'originale di un SRT importato; "" se si annulla."""
        labels = [label for label, _ in self._SOURCE_CHOICES]
        label, ok = QInputDialog.getItem(self, "Traduci in italiano",
                                         "Lingua dei sottotitoli originali:", labels, 0, False)
        if not ok:
            return ""
        return dict(self._SOURCE_CHOICES).get(label, "")

    def _on_translate_requested(self) -> None:
        """"Traduci in italiano" dall'editor: la schermata di avanzamento blocca l'editor
        e alla fine i sottotitoli tradotti entrano con un solo passo di annullamento."""
        if self.progress.is_running():
            return
        subs = list(self.workspace.get_subtitles())
        if not subs:
            return
        if any(s.source_text for s in subs):
            # tradotto, anche solo in parte: i pezzi senza originale sono già italiani
            QMessageBox.information(self, "Traduci in italiano",
                                    "I sottotitoli sono già tradotti.")
            return
        target = "it"
        if self.project.source_language == target:
            QMessageBox.information(self, "Traduci in italiano",
                                    "I sottotitoli sono già in italiano.")
            return
        reason = llama_unavailable_reason()
        if reason:
            QMessageBox.warning(self, "Traduzione non disponibile",
                                f"Traduzione non fatta: {reason}.")
            return
        try:
            glossary = self.home.current_config().decoding.glossary
        except ValueError as e:      # prima di toccare la schermata: niente stati a metà
            QMessageBox.warning(self, "Traduzione non disponibile",
                                f"Glossario non valido. {e}")
            return
        source = self.project.source_language or self._ask_source_language()
        if not source:
            return
        config = TranscriptionConfig(
            language=AUTO_LANGUAGE if source == "auto" else source, target_language=target)
        if not self._confirm_translation_download(config):
            self.status_text.emit(f"Traduzione non fatta: {self._translation_declined}")
            return
        self._translation_from_editor = True
        self._translation_langs = (source, target)
        self._trans_index_before = self._trans_stack.currentIndex()
        self._lock_tabs()
        self.tab_bar.set_current(_TAB_TRANSCRIPTION)
        self._main_stack.setCurrentIndex(_TAB_TRANSCRIPTION)
        self.progress.prepare_translation(
            self._source_path or "",
            project_summary(self.project.subtitle_format, self.project.speakers_setting))
        self._go_progress()
        self.status_text.emit("Traduzione in corso…")
        self.progress.start_translation(
            subs, model_path=self._translation_model,
            subtitle_format=self.project.subtitle_format or "film", source_lang=source,
            target_lang=target, glossary=glossary)

    def _finish_editor_translation(self, subs: list) -> None:
        self._translation_from_editor = False
        tl = self.workspace.timeline
        tl.undo_stack.push(ReplaceSubtitlesCommand(tl.model, subs))
        self._set_translation_fields()
        self._editor_subtitles()                 # il progetto si allinea all'editor
        self._back_to_editor()
        self._write_autosave_now()
        self.status_text.emit(f"{len(subs)} sottotitoli · Traduzione completata")

    def _back_to_editor(self) -> None:
        self._trans_stack.setCurrentIndex(getattr(self, "_trans_index_before", _TRANS_DROP))
        self._unlock_tabs()
        self.tab_bar.set_current(_TAB_EDITOR)
        self._main_stack.setCurrentIndex(_TAB_EDITOR)
        self._refresh_project_info()
        self._refresh_editor_badge()

    def _write_autosave_now(self) -> None:
        """Autosave subito (fra trascrizione e traduzione passano minuti)."""
        try:
            _ensure_session_lock()
            save_project(self.project, str(self.autosave_path()))
        except Exception:
            logger.warning("Scrittura autosave fallita: %s", self.autosave_path(),
                           exc_info=True)

    def _show_transcribed(self, segments: list, source_path: str,
                          translated: bool = False, note: str = "") -> None:
        """Risultato, editor e stato a fine lavoro (trascrizione, o traduzione); ``note``
        va sopra l'anteprima (perché la traduzione non c'è)."""
        self._segments_raw = segments
        self._source_path  = source_path
        self._editor_loaded = False
        self._unsaved_result = True

        self._install_transcribed(segments, source_path)
        self._refresh_project_info()
        self._set_caption_style(
            subtitle_render.default_caption_style(self.project.subtitle_format))

        n = len(segments)
        self.status_text.emit(f"{n} sottotitoli · Trascrizione completata")
        self._set_title(Path(source_path).stem)

        self._add_to_recent(source_path)
        self.result.show_result(segments, source_path, translated=translated, note=note)
        self.result.set_modified_badge(False)
        self._go_result()
        self._unlock_tabs()
        self._refresh_editor_badge()

    def _on_transcription_failed(self, err: str):
        self.status_text.emit(f"Errore: {err}")

    # ── ResultWidget handlers ──────────────────────────────────────────────────

    def _load_raw_into_editor(self) -> bool:
        """
        Carica i segmenti dell'ultima trascrizione nell'editor, chiedendo conferma
        se l'editor contiene modifiche non salvate. False se l'utente annulla.
        """
        if not self.confirm_discard_changes(include_result=False):
            return False
        self.workspace.load_result(self._segments_raw, self._source_path)
        self._editor_loaded = True
        self._refresh_editor_badge()
        return True

    def _on_open_editor(self):
        if not self._editor_loaded and not self._load_raw_into_editor():
            return
        self.editor_tab.show_workspace()
        self.tab_bar.set_current(_TAB_EDITOR)
        self._main_stack.setCurrentIndex(_TAB_EDITOR)
        self._refresh_editor_badge()

    def _on_new_transcription_from_result(self):
        if not self.confirm_discard_changes():
            return
        self._reset_project()
        self._lock_tabs()
        self._go_drop()

    # ── Load v2srt / srt ──────────────────────────────────────────────────────

    def load_v2srt(self, path: str):
        """Carica un .v2srt direttamente nell'editor (chiede conferma se modificato)."""
        if not self.confirm_discard_changes():
            return
        try:
            project, _ = load_project(path)
        except Exception as e:
            logger.warning("Apertura progetto fallita: %s", path, exc_info=True)
            QMessageBox.critical(self, "Errore apertura",
                                 f"Impossibile aprire il progetto:\n{e}")
            return

        self._apply_loaded_project(project)

        if project.source_path and Path(project.source_path).exists():
            media_name = Path(project.source_path).stem
        else:
            media_name = Path(path).stem

        n = len(project.subtitles)
        self.status_text.emit(f"{n} sottotitoli · Progetto aperto: {Path(path).name}")
        self._set_title(media_name)
        self._add_to_recent(path)

        self.editor_tab.show_workspace()
        self._unlock_tabs()
        self.tab_bar.set_current(_TAB_EDITOR)
        self._main_stack.setCurrentIndex(_TAB_EDITOR)
        self._refresh_editor_badge()

    def _apply_loaded_project(self, project: SubtitleProject):
        """
        Installa un progetto caricato da file (.v2srt o autosave): stato, editor e
        preview risincronizzati. `_segments_raw` resta sempre una lista di dict.
        """
        self.project = project
        self._source_path = project.source_path
        self._segments_raw = [s.to_dict() for s in project.subtitles]
        self._editor_loaded = True
        self._unsaved_result = False
        self._video_language = project.source_language
        self.workspace.load_content(project.subtitles, project.source_path,
                                    project.speaker_names)
        self._set_caption_style(project.caption_style)
        self._refresh_project_info()

    def _refresh_project_info(self) -> None:
        """Nell'editor: come è stato trascritto il progetto (formato e voci) e, se
        tradotto, "en → it" (solo finché c'è un originale: annullata la traduzione sparisce)."""
        subs = self.workspace.get_subtitles() or self.project.subtitles
        translated = any(s.source_text for s in subs)
        self.workspace.timeline.set_project_info(project_summary(
            self.project.subtitle_format, self.project.speakers_setting,
            self.project.source_language if translated else "",
            self.project.target_language if translated else ""))

    def _on_caption_style_chosen(self, key: str) -> None:
        """Stile scelto nella tab Esportazione: una modifica annullabile del progetto."""
        new = subtitle_render.caption_style(key).key
        old = self.project.caption_style
        if new != self.project.caption_style:
            self.workspace.timeline.undo_stack.push(
                CaptionStyleCommand(self._set_caption_style, old, new))

    def _set_caption_style(self, key: str) -> None:
        """Stile dei sottotitoli sul video del progetto: anteprima, tab Esportazione e video
        esportato (salvato nel .v2srt)."""
        key = subtitle_render.caption_style(key).key
        self.project.caption_style = key
        self.workspace.preview.set_caption_style(key)
        self.export_tab.set_caption_style(key)

    def _load_srt(self, path: str):
        if not self.confirm_discard_changes():
            return
        try:
            from core.srt_io import parse_srt
            subtitles = parse_srt(path)
        except Exception as e:
            logger.warning("Lettura SRT fallita: %s", path, exc_info=True)
            QMessageBox.critical(self, "Errore apertura SRT",
                                 f"Impossibile leggere il file SRT:\n{e}")
            return

        # Stesso percorso del caricamento .v2srt: stato, badge, export, autosave e
        # preview fanno riferimento all'SRT importato
        self._apply_loaded_project(SubtitleProject(source_path=str(path), subtitles=subtitles))
        self.editor_tab.show_workspace()

        n = len(subtitles)
        self._set_title(Path(path).stem)
        self.status_text.emit(f"{n} sottotitoli · SRT importato: {Path(path).name}")
        self._add_to_recent(path)

        self._unlock_tabs()
        self.tab_bar.set_current(_TAB_EDITOR)
        self._main_stack.setCurrentIndex(_TAB_EDITOR)
        self._refresh_editor_badge()

    # ── Apertura file generica ─────────────────────────────────────────────────

    def open_path(self, path: str):
        """Dispatch: .v2srt → editor, .srt → editor, video/audio → Drop pre-caricato."""
        # INV5: non sovrascrivere lo stato mentre un worker è attivo
        if self.progress.is_running():
            job = self._running_job()
            QMessageBox.warning(
                self, f"{job.capitalize()} in corso",
                f"C'è una {job} in corso. Attendi il completamento "
                "o annullala prima di aprire un altro file.",
            )
            return
        ext = Path(path).suffix.lower()
        if ext == ".v2srt" or is_v2srt(path):
            self.load_v2srt(path)
        elif ext == ".srt":
            self._load_srt(path)
        else:
            self.tab_bar.set_current(_TAB_TRANSCRIPTION)
            self._main_stack.setCurrentIndex(_TAB_TRANSCRIPTION)
            self._go_drop()
            self.home.preload_file(path)

    # ── Export ────────────────────────────────────────────────────────────────

    def do_export(self):
        if not self._editor_subtitles():
            QMessageBox.warning(self, "Nessun sottotitolo",
                                "Non ci sono sottotitoli da esportare.")
            return

        self._export_panel.refresh_from_project()
        self._export_panel.setWindowTitle("Esporta sottotitoli")
        self._export_panel.adjustSize()
        self._export_panel.resize(max(520, self._export_panel.width()),
                                  self._export_panel.sizeHint().height())
        self._export_panel.show()
        self._export_panel.raise_()
        self._export_panel.activateWindow()

    # Slot senza lambda (una lambda che cattura self crea cicli non raccoglibili)
    def _on_tl_export_vtt(self, *_a) -> None:
        self._save_as(self._editor_subtitles(), ".vtt")

    def _on_tl_export_txt(self, *_a) -> None:
        self._save_as(self._editor_subtitles(), ".txt")

    def _on_tl_export_ass(self, *_a) -> None:
        self._save_as(self._editor_subtitles(), ".ass")

    def _on_tab_export_srt(self, *_a) -> None:
        self._save_as(self.export_tab.current_subtitles(), ".srt")

    def _on_tab_export_vtt(self, *_a) -> None:
        self._save_as(self.export_tab.current_subtitles(), ".vtt")

    def _on_tab_export_txt(self, *_a) -> None:
        self._save_as(self.export_tab.current_subtitles(), ".txt")

    def _on_tab_export_ass(self, *_a) -> None:
        self._save_as(self.export_tab.current_subtitles(), ".ass")

    def _on_tab_save_v2srt(self, *_a) -> None:
        self._save_as(self.export_tab.project_subtitles(), V2SRT_EXT)

    def save_v2srt(self):
        self._save_as(self._editor_subtitles(), V2SRT_EXT)

    def _editor_subtitles(self) -> list:
        """I sottotitoli dell'editor, o quelli della trascrizione se l'editor non li ha
        ancora; il progetto si allinea a quelli."""
        subs = self.workspace.get_subtitles()
        if subs:
            self.project.subtitles = subs
            self.project.speaker_names = self.workspace.timeline.model.speaker_names()
        elif self._segments_raw:
            self.project.load_from_segments(self._segments_raw, self._source_path)
        else:
            return []
        return self.project.subtitles

    def _save_as(self, subs: list, ext: str) -> None:
        """Chiede dove salvare ``subs`` nel formato ``ext`` e scrive il file. Unica strada
        per il menu dell'editor, la tab Esportazione e Salva progetto (⇧⌘S)."""
        fmt = export_formats.BY_EXT[ext]
        noun = "salvare" if fmt.is_project else "esportare"
        if not subs:
            QMessageBox.warning(self, "Nessun sottotitolo",
                                f"Non ci sono sottotitoli da {noun}.")
            return
        source = self.project.source_path or self._source_path
        initial = str(Path(source).with_suffix(ext)) if source else ""
        title = "Salva progetto" if fmt.is_project else "Esporta…"
        path = ask_save_path(self, fmt, title, initial)
        if not path:
            return
        if fmt.is_project and self.workspace.get_subtitles():
            # anche dalla tab Esportazione: i nomi dati alle persone stanno nell'editor
            self.project.speaker_names = self.workspace.timeline.model.speaker_names()
        try:
            export_formats.write(subs, path, ext, source, self.project)
        except Exception as e:  # noqa: BLE001 — qualsiasi errore di scrittura va mostrato
            QMessageBox.critical(
                self, "Errore salvataggio" if fmt.is_project else "Errore esportazione",
                f"Impossibile salvare il file:\n{e}")
            return
        if fmt.is_project:
            self._add_to_recent(path)       # File → Apri recenti, senza doverlo riaprire
            self._mark_saved(path, "Progetto salvato")
        else:
            self.status_text.emit(f"Esportato: {Path(path).name}")

    # ── Video con i sottotitoli impressi ───────────────────────────────────────

    def _on_tab_export_video(self, *_a) -> None:
        """Esporta un MP4 con i sottotitoli della tab Esportazione impressi nell'immagine,
        con avanzamento e Annulla (lavoro in ``core.burn_in``, in un thread)."""
        from PySide6.QtWidgets import QFileDialog, QProgressDialog
        from core import burn_in

        if self._burn_worker is not None:
            return
        subs = [s for s in self.export_tab.current_subtitles() if s.text.strip()]
        cues = [(s.start, s.end, s.text) for s in subs]
        words = [word_spans(s) for s in subs]
        caption = subtitle_render.caption_style(self.project.caption_style)
        if not cues:
            QMessageBox.warning(self, "Nessun sottotitolo",
                                "Non ci sono sottotitoli da imprimere nel video.")
            return
        src = self._source_path
        if not src or not os.path.isfile(src):
            QMessageBox.warning(self, "Video non trovato",
                                "Il video originale non si trova più: riaprilo e riprova.")
            return
        if not burn_in.ffmpeg_path():
            QMessageBox.warning(self, "ffmpeg mancante",
                                "Per esportare il video serve ffmpeg, che non è stato trovato.")
            return

        initial = str(Path(src).with_name(f"{Path(src).stem} sottotitolato.mp4"))
        path, _ = QFileDialog.getSaveFileName(
            self, "Esporta video con sottotitoli", initial, "Video MP4 (*.mp4)")
        if not path:
            return
        if not path.lower().endswith(".mp4"):
            path += ".mp4"
        if os.path.abspath(path) == os.path.abspath(src):
            QMessageBox.warning(self, "Scegli un altro nome",
                                "Il video esportato non può sostituire quello originale.")
            return

        dlg = QProgressDialog("Esportazione del video con i sottotitoli…", "Annulla",
                              0, 1000, self)
        dlg.setWindowTitle("Video con sottotitoli")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        worker = BurnInWorker(src, cues, path, caption=caption, words=words)
        self._burn_worker, self._burn_dialog = worker, dlg
        worker.progress.connect(lambda v: dlg.setValue(int(v * 1000)))
        worker.done.connect(self._on_burn_done)
        worker.failed.connect(self._on_burn_failed)
        worker.cancelled.connect(self._finish_burn)
        dlg.canceled.connect(worker.request_cancel)
        dlg.show()
        worker.start()

    def _finish_burn(self) -> None:
        """Chiude l'avanzamento e libera il thread (che ha già finito)."""
        worker, dlg = self._burn_worker, self._burn_dialog
        self._burn_worker = self._burn_dialog = None
        if dlg is not None:
            try:
                dlg.canceled.disconnect()
            except (RuntimeError, TypeError):
                pass
            dlg.close()
            dlg.deleteLater()
        if worker is not None:
            worker.wait(5000)
            if hasattr(worker, "deleteLater"):
                worker.deleteLater()

    def _on_burn_done(self, path: str) -> None:
        self._finish_burn()
        box = QMessageBox(QMessageBox.Information, "Video esportato",
                          f"Video con i sottotitoli salvato in:\n{path}", QMessageBox.Ok, self)
        reveal = box.addButton("Mostra nella cartella", QMessageBox.ActionRole)
        box.exec()
        if box.clickedButton() is reveal:
            platform_support.reveal_in_file_manager(path)

    def _on_burn_failed(self, message: str) -> None:
        self._finish_burn()
        QMessageBox.critical(self, "Esportazione del video non riuscita", message)

    def _stop_burn(self) -> None:
        """Annulla un'esportazione video in corso e aspetta il thread (chiusura progetto)."""
        worker = self._burn_worker
        if worker is not None:
            worker.request_cancel()
            worker.wait(10000)
        self._finish_burn()

    def _on_exported(self, path: str):
        """Dalla finestra Esporta: solo il .v2srt salva il progetto."""
        if Path(path).suffix.lower() == V2SRT_EXT:
            self._mark_saved(path, "Salvato")
        else:
            self.status_text.emit(f"Esportato: {Path(path).name}")

    def _mark_saved(self, path: str, label: str):
        """Allinea lo stato dopo un salvataggio riuscito del progetto (INV2: badge ↔
        modifiche). Un'esportazione (SRT, VTT…) no: perde voci, stile e originali."""
        self.workspace.mark_saved()
        self.project.modified = False
        self._unsaved_result = False
        self.status_text.emit(f"{label}: {Path(path).name}")
        self.modified_changed.emit(False)
        self.result.set_modified_badge(False)
        self._delete_autosave()

    # ── Status / badge ────────────────────────────────────────────────────────

    def _on_subtitles_changed(self):
        subs = self.workspace.get_subtitles()
        self.project.subtitles = subs
        self.project.modified  = self.workspace.is_modified()
        n = len(subs)
        mod = self.workspace.is_modified()
        self.status_text.emit(f"{n} sottotitoli{'  ·  Modificato' if mod else ''}")
        self.modified_changed.emit(mod)
        self._refresh_editor_badge()
        self._refresh_modified_badge()
        self._refresh_project_info()     # "en → it" sparisce se la traduzione è annullata
        # Aggiorna export tab in tempo reale se già visibile
        if self.tab_bar.current() == _TAB_EXPORT:
            self._refresh_export_tab()

    def _refresh_export_tab(self):
        """Aggiorna ExportTab con lo stato corrente del progetto."""
        editor_subs = self.workspace.get_subtitles()
        self.export_tab.refresh(
            segments_raw=self._segments_raw,
            editor_subs=editor_subs,
            source_path=self._source_path,
            is_modified=self.workspace.is_modified(),
            subtitle_format=self.project.subtitle_format,
        )

    def _refresh_editor_badge(self):
        has_subs = bool(self.workspace.get_subtitles())
        self.tab_bar.set_editor_badge(has_subs)

    def _refresh_modified_badge(self):
        if not self._editor_loaded:
            self.result.set_modified_badge(False)
            return
        editor_subs = self.workspace.get_subtitles()
        if not editor_subs or not self._segments_raw:
            self.result.set_modified_badge(False)
            return
        diverged = (len(editor_subs) != len(self._segments_raw)) or self.workspace.is_modified()
        self.result.set_modified_badge(diverged)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _unlock_tabs(self):
        """Sblocca Editor e Esportazione — chiamato quando arrivano i primi sub."""
        self.tab_bar.set_unlocked(True)

    def _lock_tabs(self):
        """Blocca Editor e Esportazione, torna a Trascrizione — chiamato al reset."""
        self.tab_bar.set_unlocked(False)

    def _set_title(self, title: str):
        self._title = title
        self.title_changed.emit(title)

    def _reset_project(self):
        """Resetta lo stato del progetto a vuoto."""
        self._segments_raw = []
        self._source_path  = ""
        self.project = SubtitleProject()
        self._editor_loaded = False
        self._unsaved_result = False
        self._video_language = ""
        # Svuota anche la timeline e azzera lo stato modificato: l'utente ha già
        # confermato lo scarto — senza questo can_close() richiederebbe una
        # seconda conferma per modifiche ormai scartate
        self.workspace.timeline.load_subtitles([])
        self.workspace.mark_saved()
        self._set_caption_style("")
        self._refresh_project_info()

    def confirm_discard_changes(self, include_result: bool = True) -> bool:
        """
        Punto UNICO di conferma prima di sostituire/scartare il contenuto dell'editor.

        Se l'editor non ha modifiche non salvate (e, con ``include_result``, non c'è un
        risultato di trascrizione o traduzione mai salvato) ritorna True senza chiedere.
        Altrimenti chiede Salva / Non salvare / Annulla:
          - Salva       → salva il progetto .v2srt; True solo se il salvataggio riesce
          - Non salvare → True (le modifiche verranno scartate dal chiamante)
          - Annulla     → False (il chiamante non deve toccare l'editor)
        """
        modified = self.workspace.is_modified()
        unsaved = include_result and self._unsaved_result and bool(self._segments_raw)
        if not modified and not unsaved:
            return True
        n = len(self.workspace.get_subtitles() or self._segments_raw)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Modifiche non salvate")
        box.setText("L'editor contiene modifiche non salvate." if modified
                    else "Il risultato non è ancora stato salvato.")
        box.setInformativeText(
            f"{n} sottotitoli. Vuoi salvare il progetto prima di continuare?"
        )
        box.setStandardButtons(QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Save)
        box.setEscapeButton(QMessageBox.Cancel)
        for btn, label in ((QMessageBox.Save, "Salva…"),
                           (QMessageBox.Discard, "Non salvare"),
                           (QMessageBox.Cancel, "Annulla")):
            b = box.button(btn)
            if b is not None:
                b.setText(label)
        ans = box.exec()
        if ans == QMessageBox.Save:
            self.save_v2srt()
            return not self.workspace.is_modified() and not (unsaved and self._unsaved_result)
        return ans == QMessageBox.Discard

    def can_close(self) -> bool:
        """
        Verifica se il progetto può essere chiuso (chiede conferma all'utente).
        Non ferma nulla: il worker viene annullato solo in teardown(), dopo che
        TUTTE le conferme sono state date.
        """
        if self.progress.is_running():
            job = self._running_job()
            ans = QMessageBox.question(
                self, f"{job.capitalize()} in corso",
                f"La {job} è in corso. Chiudere comunque?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return False

        return self.confirm_discard_changes()

    def _running_job(self) -> str:
        """Il lavoro in corso, per le domande: "traduzione" o "trascrizione"."""
        return "traduzione" if self.progress.is_translating() else "trascrizione"

    def teardown(self):
        """
        Chiamato da MainWindow prima di rimuovere il widget: ferma timer, annulla
        il worker di trascrizione (sganciandolo: il chiamante attende i thread
        sganciati con wait_detached_threads) e chiude il pannello export flottante.
        """
        self._autosave_timer.stop()
        # Sgancia il QThread dal widget: distruggerlo mentre gira = crash Qt
        self.progress.detach_and_stop()
        self._stop_burn()
        self._export_panel.close()
        self._delete_autosave()

    # ── File recenti ──────────────────────────────────────────────────────────

    @staticmethod
    def _add_to_recent(path: str):
        add_recent(QSettings("VideoSRT", "v2"), path)

    # ── Autosave ──────────────────────────────────────────────────────────────

    def _current_project(self) -> SubtitleProject:
        return self.project

    def autosave_path(self) -> Path:
        return platform_support.app_cache_dir() / autosave_name(self._project_number)

    def _autosave(self):
        """Salva una copia di sicurezza solo se ci sono modifiche non salvate."""
        subs = self.workspace.get_subtitles()
        if not subs or not self.workspace.is_modified():
            return
        try:
            _ensure_session_lock()
            self.project.subtitles = list(subs)
            self.project.speaker_names = self.workspace.timeline.model.speaker_names()
            save_project(self.project, str(self.autosave_path()))
        except Exception:
            logger.warning("Scrittura autosave fallita: %s", self.autosave_path(),
                           exc_info=True)

    def _delete_autosave(self):
        try:
            self.autosave_path().unlink(missing_ok=True)
        except Exception:
            logger.warning("Eliminazione autosave fallita: %s", self.autosave_path(),
                           exc_info=True)

    def restore_from_autosave(self, path: str) -> bool:
        """
        Carica un file autosave senza chiedere conferma.
        Ritorna True solo se il ripristino è riuscito: il chiamante elimina il
        file di autosave SOLO in quel caso. Il progetto ripristinato è marcato
        modificato (non è mai stato salvato dall'utente).
        """
        try:
            project, _ = load_project(path)
        except Exception:
            logger.warning("Ripristino autosave fallito: %s", path, exc_info=True)
            return False

        self._apply_loaded_project(project)
        self.workspace.timeline.mark_modified()
        if project.source_path and Path(project.source_path).exists():
            self._set_title(Path(project.source_path).stem)
        else:
            self._set_title(f"Progetto {self._project_number} (ripristinato)")
        self.editor_tab.show_workspace()
        self._unlock_tabs()
        self.tab_bar.set_current(_TAB_EDITOR)
        self._main_stack.setCurrentIndex(_TAB_EDITOR)
        self._refresh_editor_badge()
        self.modified_changed.emit(True)
        return True

    # ── Accesso undo/redo/find (per menu MainWindow) ──────────────────────────

    @property
    def timeline(self):
        return self.workspace.timeline

    def is_editor_current(self) -> bool:
        """True se l'utente sta guardando l'editor con dei sottotitoli caricati."""
        return (self.tab_bar.current() == _TAB_EDITOR
                and bool(self.workspace.get_subtitles()))

    def _show_editor_if_content(self) -> bool:
        if not self.workspace.get_subtitles():
            return False
        self.tab_bar.set_current(_TAB_EDITOR)
        return True

    def find_inline(self):
        """Ctrl+F: porta il focus sulla ricerca inline della timeline."""
        if self._show_editor_if_content():
            self.timeline.focus_search()

    def find_replace(self):
        """Apre il dialog Trova e sostituisci sull'editor."""
        if self._show_editor_if_content():
            self.timeline.open_find_replace()

    def show_export_tab(self):
        """Ctrl+E: apre la tab Esportazione (se sbloccata)."""
        if self.tab_bar.is_unlocked():
            self.tab_bar.set_current(_TAB_EXPORT)
