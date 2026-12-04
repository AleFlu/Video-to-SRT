"""
progress_widget.py — Schermata Progress (Stato 1), "Bianco e nero".

Colonna sinistra: file e impostazioni, percentuale grande, barra sottile, elenco
delle cinque fasi (ricavato dai messaggi di stato del worker), "Interrompi".
Colonna destra (520 px): pannello "Log" con orario per riga e "Copia log".
Avvia il worker QThread internamente via start(source_path, settings).

Segnali:
  transcription_done(segments: list, source_path: str)
  transcription_cancelled()
  transcription_failed(error: str)
"""

from __future__ import annotations
import logging
import time
import warnings
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QSettings, Qt, Signal, QThread, QTimer
from PySide6.QtGui import QPainter, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QSizePolicy,
    QPushButton, QProgressBar, QPlainTextEdit, QMessageBox,
)

from core.constants import SUPPORTED_AUDIO_EXTS
from core.transcription_worker import TranscriptionWorker
from core.translation_models import speed_key
from core.translation_worker import TranslationWorker
from core.work_locks import WorkLocks
from ui.widgets import ElidedLabel
from ui import icons, theme
import platform_support

log = logging.getLogger(__name__)

def settings_summary(settings: dict, config=None) -> str:
    """Riepilogo della trascrizione in corso: modello, formato, voci e VAD. ``config``
    (TranscriptionConfig) dà formato e voci; None = predefiniti."""
    from core.transcription_config import TranscriptionConfig, format_name, speakers_name
    config = config or TranscriptionConfig()
    return "  ·  ".join((
        str(settings.get("model_size") or "—"),
        format_name(config.readability.subtitle_format),
        speakers_name(config.speakers),
        f"VAD {'attivo' if settings.get('vad_filter') else 'disattivo'}",
    ))

# Thread sganciati da widget distrutti (vedi detach_and_stop): le tuple (thread,
# worker) tengono vivi i wrapper Python finché il thread non termina.
_DETACHED: list = []


def _release_detached(t):
    for pair in list(_DETACHED):
        if pair[0] is t:
            _DETACHED.remove(pair)
            pair[1].deleteLater()
            t.deleteLater()


def wait_detached_threads(timeout_ms: int = 3000):
    """Attende (con timeout) i thread sganciati — da chiamare alla chiusura app.

    Un thread ancora in esecuzione dopo l'attesa non deve mai essere distrutto da Qt
    ("QThread: Destroyed while thread is still running"): resta referenziato in
    ``_DETACHED`` e senza parent, così il teardown di QApplication non lo elimina.
    """
    for t, _w in list(_DETACHED):
        if t.wait(timeout_ms):
            continue
        log.warning("Thread di trascrizione ancora attivo alla chiusura: lo si lascia "
                    "terminare con il processo")
        t.setParent(None)


def has_running_detached_threads() -> bool:
    """True se esiste un thread sganciato ancora in esecuzione."""
    return any(t.isRunning() for t, _w in _DETACHED)


# ── Un lavoro pesante alla volta fra i progetti ───────────────────────────────
# Su un Mac da 8 GB due modelli di traduzione, o Whisper e il modello di traduzione, non
# stanno in memoria insieme: la traduzione parte solo quando nessun altro progetto lavora,
# e una trascrizione non parte mentre un altro progetto traduce (due trascrizioni insieme
# sì: usano lo stesso modello Whisper). Chi non può partire aspetta in coda e parte da
# solo appena tocca a lui.

TRANSCRIPTION = "transcription"
TRANSLATION = "translation"
DOWNLOAD = "download"         # modello di traduzione: non occupa memoria, non aspetta nessuno


# Ogni quanto chi è in coda per un'altra copia dell'app riprova (lei non ci avvisa)
POLL_MS = 2000


class _Activity(QObject):
    """I thread di lavoro di tutti i progetti (anche quelli sganciati da un progetto
    chiuso, finché girano) e i ProgressWidget in attesa, in ordine di arrivo. Le stesse
    regole valgono fra copie dell'app diverse con le serrature di ``core.work_locks``."""

    def __init__(self):
        super().__init__()
        self._running: dict = {}      # QThread → TRANSCRIPTION | TRANSLATION | DOWNLOAD
        self._waiting: list = []      # ProgressWidget in coda
        self._locks = WorkLocks()
        self._poll = QTimer(self)
        self._poll.timeout.connect(self.wake)

    def busy_for(self, kind: str) -> bool:
        kinds = set(self._running.values()) - {DOWNLOAD}
        return bool(kinds) if kind == TRANSLATION else TRANSLATION in kinds

    def can_start(self, kind: str) -> bool:
        """True se ``kind`` può partire adesso, qui e nelle altre copie dell'app (in quel
        caso la serratura è già presa: il lavoro va lanciato e registrato con ``add``)."""
        if kind == DOWNLOAD:
            return True
        if self.busy_for(kind):
            return False
        if kind == TRANSLATION:
            return self._locks.start_translation()
        return self._locks.start_transcription()

    def add(self, thread: QThread, kind: str) -> None:
        self._running[thread] = kind
        # thread sganciato (progetto chiuso): conta finché non finisce davvero
        thread.finished.connect(self._on_thread_finished)

    def remove(self, thread: QThread) -> None:
        if self._running.pop(thread, None) is not None:
            kinds = set(self._running.values())
            if TRANSLATION not in kinds:
                self._locks.end_translation()
            if TRANSCRIPTION not in kinds:
                self._locks.end_transcription()
            self.wake()

    def _on_thread_finished(self) -> None:
        thread = self.sender()
        if thread is not None and thread in self._running:
            thread.wait(2000)
            self.remove(thread)

    def enqueue(self, widget) -> None:
        if widget not in self._waiting:
            self._waiting.append(widget)
        if not self._poll.isActive():
            self._poll.start(POLL_MS)

    def dequeue(self, widget) -> None:
        if widget in self._waiting:
            self._waiting.remove(widget)
        if not self._waiting:
            self._poll.stop()

    def wake(self) -> None:
        """Fa partire, in ordine, chi in coda adesso può."""
        for widget in list(self._waiting):
            if widget in self._waiting and self.can_start(widget._pending[0]):
                self._waiting.remove(widget)
                widget._launch_pending()
        if not self._waiting:
            self._poll.stop()


_ACTIVITY: Optional[_Activity] = None


def _activity() -> _Activity:
    global _ACTIVITY
    if _ACTIVITY is None:
        _ACTIVITY = _Activity()
    return _ACTIVITY


# ── Fasi della trascrizione ───────────────────────────────────────────────────
# Ricavate dai messaggi di stato già emessi da engine/worker, per parole chiave.
# Un messaggio sconosciuto aggiorna solo la riga di stato: l'elenco non si rompe
# se i testi cambiano.

PHASES = (
    "Pre-elaborazione audio",
    "Caricamento modello",
    "Trascrizione",
    "Segmentazione sottotitoli",
    "Ottimizzazione timing",
)

_PH_PENDING, _PH_ACTIVE, _PH_DONE = "pending", "active", "done"

# Nomi delle lingue d'arrivo nella fase della traduzione ("Traduzione in italiano")
_TARGET_NAMES = {"it": "italiano", "en": "inglese", "es": "spagnolo", "fr": "francese",
                 "de": "tedesco"}


# La velocità della traduzione si impara solo se il modello ha tradotto almeno questa
# parte dei sottotitoli (il resto era in cache): con pochi il caricamento del modello pesa
# troppo, con nessuno la velocità sarebbe irreale
MIN_MODEL_SHARE = 0.5


def translation_speed(secs: float, subtitles: int, cached: float) -> Optional[float]:
    """Secondi per sottotitolo tradotto dal modello: ``secs`` di lavoro su ``subtitles``
    sottotitoli, di cui la frazione ``cached`` già in cache. None se non è misurabile."""
    share = 1.0 - max(0.0, min(1.0, cached))
    if subtitles <= 0 or share < MIN_MODEL_SHARE:
        return None
    return round(secs / (subtitles * share), 3)


def translation_phase_name(target_lang: str) -> str:
    return f"Traduzione in {_TARGET_NAMES.get(target_lang, target_lang)}"


def phase_for_status(msg: str) -> Optional[int]:
    """Indice (0-4) della fase a cui appartiene il messaggio di stato; None se ignoto."""
    m = (msg or "").lower()
    if "download del modello" in m or m.endswith("scaricato"):
        return None   # download prima della trascrizione: solo riga di stato e barra
    if "ottimizzazione timing" in m or "generazione file" in m or m.startswith("completato"):
        return 4
    if "segmentazione" in m or m.startswith("trascrizione completata"):
        return 3
    if "pre-elaborazione" in m or "audio pre-elaborato" in m or "audio ripulito" in m:
        return 0
    if "caricamento modello" in m or m.startswith("modello") or "pre-caricamento" in m:
        return 1
    if ("trascrizione in corso" in m or "elaborazione audio" in m or m.startswith("lingua:")
            or "allineamento" in m or "trascrizione" in m):
        return 2
    return None


# ── Tempo rimanente ──────────────────────────────────────────────────────────
# Il motore riporta l'avanzamento così: 0–15 % download, audio e modello; 15–90 % la
# trascrizione vera (in proporzione all'audio già trascritto); poi recupero e segmentazione.
_ETA_START = 0.15
_ETA_END = 0.90
_ETA_MIN_SPAN = 0.05      # avanzamento minimo prima di stimare
_ETA_MIN_S = 5.0          # e tempo minimo


def remaining_text(seconds: float) -> str:
    """Testo del tempo rimanente ("Circa 3 min rimanenti", "Meno di un minuto"…)."""
    if seconds < 10:
        return "Quasi finito"
    if seconds < 45:
        return "Meno di un minuto"
    if seconds < 90:
        return "Circa un minuto rimanente"
    return f"Circa {round(seconds / 60)} min rimanenti"


class RemainingEstimate:
    """Stima del tempo rimanente dalla velocità della trascrizione vera e propria."""

    def __init__(self):
        self._start: Optional[tuple] = None     # (istante, avanzamento) a inizio trascrizione
        self._estimate: Optional[tuple] = None  # (istante, secondi rimanenti)

    def update(self, pct: float, now: float) -> Optional[float]:
        """Nuovo avanzamento; restituisce i secondi rimanenti o None se è presto."""
        if pct < _ETA_START:
            return None
        if self._start is None:
            self._start = (now, pct)
            return None
        t0, p0 = self._start
        done, elapsed = pct - p0, now - t0
        if done < _ETA_MIN_SPAN or elapsed < _ETA_MIN_S:
            return None
        left = max(0.0, (_ETA_END - min(pct, _ETA_END)) * elapsed / done)
        self._estimate = (now, left)
        return left

    def remaining(self, now: float) -> Optional[float]:
        """Ultima stima, scalata del tempo passato da allora (mai negativa)."""
        if self._estimate is None:
            return None
        t, left = self._estimate
        return max(0.0, left - (now - t))


def elapsed_text(seconds: float, prefix: str = "In corso da") -> str:
    """Tempo trascorso: "In corso da 0:42", "Completata in 1:05:30"."""
    total = int(max(0.0, seconds))
    h, rest = divmod(total, 3600)
    m, sec = divmod(rest, 60)
    clock = f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"
    return f"{prefix} {clock}"


def audio_clock(seconds: float) -> str:
    """Posizione nell'audio per le frasi nel log: "01:23" o "1:02:03"."""
    total = int(max(0.0, seconds))
    h, rest = divmod(total, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


# Secondi di elaborazione per secondo di parlato, finché l'app non ha misurato questo Mac
# (Mac M1 8 GB, CPU int8). Dopo ogni trascrizione si usa la velocità misurata.
_PRIOR_SECS_PER_SPEECH_S = {
    "tiny": 0.1, "base": 0.15, "small": 0.35, "medium": 0.8,
    "large-v3-turbo": 0.4, "large-v3": 1.3,
}
SPEED_KEY = "progress/secs_per_speech_s/"
_SPEED_MIN_SPEECH_S = 10.0      # clip troppo corte non insegnano niente


def expected_speed(model: str) -> float:
    """Secondi di elaborazione per secondo di parlato: misurati qui, o tipici del modello."""
    raw = QSettings("VideoSRT", "v2").value(SPEED_KEY + model)
    try:
        value = float(raw)
        if 0.01 < value < 20:
            return value
    except (TypeError, ValueError):
        pass
    return _PRIOR_SECS_PER_SPEECH_S.get(model, 1.0)


def remember_speed(model: str, secs: float, speech_s: float) -> None:
    """Salva la velocità misurata (media con la precedente, così un caso strano pesa poco)."""
    if speech_s < _SPEED_MIN_SPEECH_S or secs <= 0:
        return
    measured = secs / speech_s
    settings = QSettings("VideoSRT", "v2")
    old = settings.value(SPEED_KEY + model)
    try:
        measured = (float(old) + measured) / 2 if old is not None else measured
    except (TypeError, ValueError):
        pass
    settings.setValue(SPEED_KEY + model, round(measured, 3))


class SmoothProgress:
    """Percentuale che sale anche tra un aggiornamento del motore e l'altro.

    Whisper riporta l'avanzamento solo a fine di ogni blocco di 30 s di audio: su file
    lunghi la percentuale restava ferma minuti interi. Tra due aggiornamenti la si fa
    salire alla velocità misurata, ma al massimo di quanto è salito il salto più grande
    visto finora (circa un blocco) e mai oltre il 90 %: se il blocco tarda, si ferma lì
    e aspetta il valore vero. Non scende mai.

    Il primo blocco (30 s di parlato: su una clip di un minuto è più di metà) non ha
    ancora una velocità misurata: con ``expect`` si usa quella attesa per il modello e la
    salita si ferma dove dovrebbe finire il blocco.
    """

    def __init__(self):
        self._start: Optional[tuple] = None     # (istante, avanzamento) a inizio trascrizione
        self._real: Optional[tuple] = None      # (istante, ultimo avanzamento vero)
        self._step = 0.0                        # salto vero più grande nella trascrizione
        self._shown = 0.0
        self._first: Optional[tuple] = None     # (istante, velocità, tetto) per il 1° blocco

    def expect(self, speech_s: float, secs_per_speech_s: float, now: float) -> None:
        """Inizia il primo blocco: ``speech_s`` di parlato a quella velocità."""
        if speech_s <= 0 or secs_per_speech_s <= 0:
            return
        span = _ETA_END - _ETA_START
        rate = span / (speech_s * secs_per_speech_s)
        # Whisper chiude il blocco all'ultima frase intera: di solito arriva prima dei 30 s
        block = span * min(1.0, 30.0 / speech_s) * 0.8
        self._first = (now, rate, min(_ETA_START + block, _ETA_END - 0.05))

    def real(self, pct: float, now: float) -> float:
        """Nuovo avanzamento dal motore; restituisce la percentuale da mostrare."""
        if self._real is not None and _ETA_START <= self._real[1] < pct <= _ETA_END:
            self._step = max(self._step, pct - self._real[1])
        if pct >= _ETA_START and self._start is None:
            self._start = (now, pct)
        self._real = (now, pct)
        return self.shown(now)

    def shown(self, now: float) -> float:
        if self._real is None:
            return self._shown
        t, pct = self._real
        value = pct
        if self._start is not None and self._step > 0 and _ETA_START <= pct < _ETA_END:
            t0, p0 = self._start
            if t > t0 and pct > p0:
                rate = (pct - p0) / (t - t0)
                cap = min(pct + self._step, _ETA_END - 0.005)
                value = min(pct + rate * (now - t), cap)
        elif self._first is not None and self._step == 0 and _ETA_START <= pct < _ETA_END:
            t1, rate, cap = self._first
            value = max(pct, min(pct + rate * (now - t1), cap))
        self._shown = max(self._shown, value)
        return self._shown


def _clock() -> str:
    """Orario locale HH:MM:SS per le righe del log."""
    return time.strftime("%H:%M:%S")


class _Spinner(QWidget):
    """Spinner circolare animato (come .spinner del design Studio)."""

    def __init__(self, size: int = 16, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self._angle = 0
        from PySide6.QtCore import QTimer
        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)
        # Il timer gira solo quando lo spinner è visibile (vedi show/hideEvent):
        # evita tick a 45ms su tab progetto nascoste

    def showEvent(self, event):
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self):
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, event):
        from PySide6.QtGui import QPen, QColor
        from PySide6.QtCore import QRectF
        c = theme.c
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        m = 2
        rect = QRectF(m, m, self._size - 2 * m, self._size - 2 * m)
        # cerchio di base
        base = QColor(c("acc_soft_2"))
        p.setPen(QPen(base, 2))
        p.drawEllipse(rect)
        # arco accento
        p.setPen(QPen(QColor(c("acc")), 2))
        p.drawArc(rect, -self._angle * 16, 90 * 16)
        p.end()


class _PhaseRow(QWidget):
    """Riga di una fase: indicatore (fatto / in corso / in attesa), nome, ultimo dettaglio."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.name = name
        self._state = _PH_PENDING
        self.setMinimumHeight(max(36, self.fontMetrics().height() + 16))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self._mark = QLabel()
        self._mark.setFixedSize(16, 16)
        lay.addWidget(self._mark)
        self._spinner = _Spinner(16)
        self._spinner.hide()
        lay.addWidget(self._spinner)
        self._name = QLabel(name)
        lay.addWidget(self._name)
        self._detail = ElidedLabel("", Qt.ElideRight)
        self._detail.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self._detail, 1)
        self.apply_palette()

    def state(self) -> str:
        return self._state

    def detail(self) -> str:
        return self._detail.full_text()

    def set_state(self, state: str):
        self._state = state
        self.apply_palette()

    def set_detail(self, text: str):
        self._detail.setText(text)

    def apply_palette(self):
        c = theme.c
        st = self._state
        self._spinner.setVisible(st == _PH_ACTIVE)
        self._mark.setVisible(st != _PH_ACTIVE)
        if st == _PH_DONE:
            self._mark.setPixmap(icons.pixmap("check", theme.qcolor("dim"), 16))
        elif st == _PH_PENDING:
            from PySide6.QtGui import QPixmap
            pix = QPixmap(32, 32)
            pix.fill(Qt.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            from PySide6.QtGui import QPen
            p.setPen(QPen(theme.qcolor("line"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(2, 2, 28, 28)
            p.end()
            pix.setDevicePixelRatio(2.0)
            self._mark.setPixmap(pix)
        name_color = {_PH_DONE: c("dim"), _PH_ACTIVE: c("text"), _PH_PENDING: c("label")}[st]
        weight = 500 if st == _PH_ACTIVE else 400
        self._name.setStyleSheet(
            f"font-size: 13px; font-weight: {weight}; color: {name_color};"
            " background: transparent;"
        )
        det = c("acc") if st == _PH_ACTIVE else c("dim")
        self._detail.setStyleSheet(
            f"font-size: 12px; color: {det}; background: transparent;"
            f" font-family: {theme.FONT_MONO};"
        )


class ProgressWidget(QWidget):
    """Schermata di trascrizione in corso."""

    transcription_done      = Signal(list, str)   # segments, source_path
    transcription_cancelled = Signal()
    transcription_failed    = Signal(str)          # error message
    language_detected       = Signal(str)          # lingua del video, appena nota
    translation_done        = Signal(list)         # sottotitoli tradotti (Subtitle)
    translation_cancelled   = Signal()
    translation_failed      = Signal(str)

    _LOG_W = 520

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("contentPanel")

        self._thread: QThread | None = None
        self._worker: TranscriptionWorker | None = None
        # Lavoro chiesto ma in coda (un altro progetto occupa la memoria): (tipo, argomenti)
        self._pending: Optional[tuple] = None
        self._download_kw: Optional[dict] = None   # traduzione che aspetta il suo download
        self._source_path: str = ""
        self._language = ""           # lingua del video detta dal motore
        self._translating = False     # il worker in corso è quello della traduzione
        self._tr_frac = 0.0           # avanzamento della traduzione (0..1)
        self._tr_info: Optional[tuple] = None   # (inizio, sottotitoli, velocità valida)
        self._tr_cached: Optional[float] = None  # parte già in cache (primo avanzamento)
        self._last_model_path: Optional[Path] = None
        self._phase_idx = -1          # fase corrente (-1 = non iniziata, 5 = tutte fatte)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── Colonna sinistra ──────────────────────────────────────────────────
        left_w = QWidget()
        left_w.setObjectName("progressLeft")
        # con il selettore: senza, lo stile vale anche per i figli e toglie lo sfondo ai
        # pulsanti "primary" (Torna alla Home appariva come un riquadro vuoto)
        left_w.setStyleSheet("QWidget#progressLeft { background: transparent; }")
        root = QVBoxLayout(left_w)
        root.setContentsMargins(40, 36, 40, 36)
        root.setSpacing(0)
        outer.addWidget(left_w, 1)

        # File: icona e nome, riepilogo delle impostazioni a destra
        file_row = QHBoxLayout()
        file_row.setSpacing(12)
        self._file_icon = QLabel()
        self._file_icon.setFixedSize(20, 20)
        file_row.addWidget(self._file_icon)
        self.file_lbl = ElidedLabel("—")
        file_row.addWidget(self.file_lbl, 3)
        self.cfg_lbl = ElidedLabel("—", Qt.ElideRight)
        self.cfg_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        file_row.addWidget(self.cfg_lbl, 4)
        root.addLayout(file_row)
        root.addSpacing(56)

        # Percentuale grande + titolo e stato
        pct_row = QHBoxLayout()
        pct_row.setSpacing(18)
        self.pct_lbl = QLabel("0%")
        self.pct_lbl.setTextFormat(Qt.RichText)
        pct_row.addWidget(self.pct_lbl, 0, Qt.AlignBottom)
        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        self.title_lbl = QLabel("Trascrizione in corso…")
        title_col.addWidget(self.title_lbl)
        # Solo avvisi (errore, annullamento, log copiato): l'avanzamento è la percentuale
        # grande, le fasi e il log
        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.hide()
        title_col.addWidget(self.status_lbl)
        time_row = QHBoxLayout()
        time_row.setSpacing(16)
        self.elapsed_lbl = QLabel("")           # "In corso da 2:15": scorre ogni secondo
        time_row.addWidget(self.elapsed_lbl)
        self.eta_lbl = QLabel("")
        self.eta_lbl.setObjectName("etaLabel")
        time_row.addWidget(self.eta_lbl)
        time_row.addStretch(1)
        title_col.addLayout(time_row)
        self._eta = RemainingEstimate()
        self._smooth = SmoothProgress()
        self._t_start: Optional[float] = None
        self._model = ""
        self._speech: Optional[tuple] = None    # (istante inizio 1° blocco, secondi di parlato)
        self._last_block: Optional[tuple] = None  # (istante, avanzamento) dell'ultimo blocco
        # Ogni secondo: tempo trascorso, percentuale tra un blocco e l'altro, stima
        self._eta_timer = QTimer(self)
        self._eta_timer.setInterval(1000)
        self._eta_timer.timeout.connect(self._tick)
        pct_row.addLayout(title_col, 1)
        root.addLayout(pct_row)
        root.addSpacing(22)

        # Barra piatta da 4 px
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedHeight(4)
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)
        root.addSpacing(44)

        # Elenco delle fasi
        phases_w = QWidget()
        phases_w.setMaximumWidth(640)
        pl = QVBoxLayout(phases_w)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)
        self._phases_layout = pl
        self._phase_rows = [_PhaseRow(name) for name in PHASES]
        for row in self._phase_rows:
            pl.addWidget(row)
        root.addWidget(phases_w)
        root.addStretch(1)

        # Interrompi + nota
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        self.stop_btn = QPushButton("Interrompi")
        self._stop_icon = icons.bind_icon(self.stop_btn, "stop", "err", 14)
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setProperty("stopButton", True)
        self.stop_btn.setFixedHeight(36)
        self.stop_btn.setMinimumWidth(190)
        self.stop_btn.setToolTip("Interrompi la trascrizione  (Esc)")
        self.stop_btn.clicked.connect(self._on_stop_clicked)
        btn_lay = QHBoxLayout(self.stop_btn)
        btn_lay.setContentsMargins(0, 0, 14, 0)
        btn_lay.setSpacing(0)
        btn_lay.addStretch(1)
        self._stop_kbd = QLabel("Esc")
        self._stop_kbd.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        btn_lay.addWidget(self._stop_kbd)
        btn_row.addWidget(self.stop_btn)
        # Dopo un errore: pulsante a sé, sempre "primary". Ricolorare "Interrompi" da
        # "danger" a "primary" su macOS lasciava un riquadro vuoto (sfondo non ridisegnato)
        self.home_btn = QPushButton("Torna alla Home")
        self.home_btn.setObjectName("primary")
        self.home_btn.setFixedHeight(36)
        self.home_btn.setMinimumWidth(190)
        self.home_btn.setToolTip("Torna alla schermata iniziale")
        self.home_btn.clicked.connect(self.transcription_cancelled.emit)
        self.home_btn.setVisible(False)
        btn_row.addWidget(self.home_btn)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        # ── Colonna destra: Log (520 px) ──────────────────────────────────────
        self._log_panel = QFrame()
        self._log_panel.setObjectName("logPanel")
        self._log_panel.setFixedWidth(self._LOG_W)
        ll = QVBoxLayout(self._log_panel)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)
        head = QFrame()
        head.setObjectName("logHead")
        head.setFixedHeight(44)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 0, 16, 0)
        hl.setAlignment(Qt.AlignVCenter)
        self._log_header = QLabel("Log")
        hl.addWidget(self._log_header)
        hl.addStretch(1)
        self.copy_log_btn = QPushButton("Copia log")
        self.copy_log_btn.setObjectName("secondary")
        icons.bind_icon(self.copy_log_btn, "copy", "text")
        self.copy_log_btn.setProperty("compact", True)
        self.copy_log_btn.setFixedHeight(28)
        self.copy_log_btn.setToolTip(
            f"Copia il log negli appunti (log completo in {platform_support.app_cache_dir()})"
        )
        self.copy_log_btn.clicked.connect(self._copy_log)
        hl.addWidget(self.copy_log_btn)
        ll.addWidget(head)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFrameShape(QFrame.NoFrame)
        self.log.setPlaceholderText("Il log apparirà qui…")
        self.log.setAccessibleName("Log della trascrizione")
        ll.addWidget(self.log, 1)
        outer.addWidget(self._log_panel)

        self._apply_palette()
        # Metodo bound (non lambda): si auto-disconnette quando il widget viene distrutto
        theme.MANAGER.theme_changed.connect(self._apply_palette)

        # Esc = Interrompi (con conferma), solo quando questa schermata è visibile
        sc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc.activated.connect(self._on_escape)

    # ---- Helpers UI ----

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), theme.qcolor("bg"))
        p.end()

    def phase_states(self) -> list:
        """Stato di ciascuna fase: "done" / "active" / "pending" (per i test)."""
        return [r.state() for r in self._phase_rows]

    def phase_details(self) -> list:
        return [r.detail() for r in self._phase_rows]

    def phase_names(self) -> list:
        return [r.name for r in self._phase_rows]

    def detected_language(self) -> str:
        """Lingua del video dell'ultima trascrizione ("" se il motore non l'ha detta)."""
        return self._language

    def _set_pct(self, pct: int):
        c = theme.c
        self.pct_lbl.setText(
            f"<span style=\"font-size: 88px; font-weight: 500;\">{pct}</span>"
            f"<span style=\"font-size: 40px; color: {c('dim')};\">%</span>"
        )

    def _reset_phases(self):
        self._phase_idx = -1
        # la fase della traduzione si aggiunge solo quando parte
        for row in self._phase_rows[len(PHASES):]:
            self._phases_layout.removeWidget(row)
            row.deleteLater()
        del self._phase_rows[len(PHASES):]
        for row in self._phase_rows:
            row.set_detail("")
            row.set_state(_PH_PENDING)
            row.setVisible(True)

    def _advance_phase(self, msg: str):
        """Aggiorna le fasi dal messaggio di stato (solo in avanti, mai errori)."""
        idx = phase_for_status(msg)
        if idx is None:
            return
        if idx > self._phase_idx:
            self._phase_idx = idx
        for i, row in enumerate(self._phase_rows):
            want = (_PH_DONE if i < self._phase_idx else
                    _PH_ACTIVE if i == self._phase_idx else _PH_PENDING)
            if row.state() != want:
                row.set_state(want)
        if idx == self._phase_idx or idx < self._phase_idx:
            row = self._phase_rows[idx]
            # la percentuale è già in alto: non sovrascrive il dettaglio della fase
            if not (idx == 2 and msg.lower().startswith("trascrizione in corso")
                    and row.detail()):
                row.set_detail(msg)

    def _finish_phases(self):
        self._phase_idx = len(PHASES)
        for row in self._phase_rows:
            row.set_state(_PH_DONE)

    def _freeze_phases(self):
        """Dopo errore o annullamento nessuna fase resta "in corso"."""
        for row in self._phase_rows:
            if row.state() == _PH_ACTIVE:
                row.set_state(_PH_PENDING)

    def _append_log(self, msg: str, color: str = "dim"):
        """Aggiunge una riga "HH:MM:SS  messaggio" (orario in colore etichetta)."""
        cur = QTextCursor(self.log.document())
        cur.movePosition(QTextCursor.End)
        if not self.log.document().isEmpty():
            cur.insertBlock()
        t_fmt = QTextCharFormat()
        t_fmt.setForeground(theme.qcolor("label"))
        m_fmt = QTextCharFormat()
        m_fmt.setForeground(theme.qcolor(color))
        cur.insertText(_clock() + "  ", t_fmt)
        cur.insertText(msg, m_fmt)
        self.log.setTextCursor(cur)
        self.log.ensureCursorVisible()

    # ---- API pubblica ----

    def start(self, source_path: str, settings: dict, config=None):
        """Avvia trascrizione. Chiamato da MainWindow dopo HomeWidget.start_requested.

        ``config`` (TranscriptionConfig) porta i parametri avanzati; None = predefiniti.
        """
        if self.is_running():
            return   # già in corso — non avviare due volte

        self._source_path = source_path
        self._language = ""
        self._translating = False
        self._model = str(settings.get("model_size") or "")
        self._speech = None
        self._last_block = None

        # Aggiorna riepilogo
        self.title_lbl.setText("Trascrizione in corso…")
        self.file_lbl.setText(Path(source_path).name)
        self.file_lbl.set_full_tooltip(source_path)
        self._file_icon.setPixmap(icons.pixmap(
            "audio" if Path(source_path).suffix.lower() in SUPPORTED_AUDIO_EXTS else "video",
            theme.qcolor("dim"), 20))
        self.cfg_lbl.setText(settings_summary(settings, config))
        self.log.clear()
        self.progress.setValue(0)
        self._set_pct(0)
        self._reset_phases()
        self._set_note("")
        self._reset_eta()
        self._t_start = time.monotonic()
        self._tick()
        self._eta_timer.start()
        self._show_stop_button()
        self.stop_btn.setEnabled(True)
        self.stop_btn.setToolTip("Interrompi la trascrizione  (Esc)")

        params = {"input_path": source_path, **settings}
        if config is not None:
            params["config"] = config
        self._request(TRANSCRIPTION, params)

    def _request(self, kind: str, args) -> None:
        """Parte subito, oppure aspetta in coda che gli altri progetti liberino la memoria."""
        self._pending = (kind, args)
        if not _activity().can_start(kind):
            _activity().enqueue(self)
            self.title_lbl.setText("In attesa dell'altro progetto…")
            self._append_log("In attesa che finisca il lavoro in un altro progetto")
            return
        self._launch_pending()

    def _launch_pending(self) -> None:
        kind, args = self._pending
        self._pending = None
        self._t_start = time.monotonic()
        if kind == TRANSCRIPTION:
            self.title_lbl.setText("Trascrizione in corso…")
            self._launch_transcription(args)
        else:
            self._launch_translation(args)

    def _cancel_pending(self) -> None:
        """Annulla un lavoro ancora in coda (mai partito): come un annullamento."""
        kind, _args = self._pending
        self._pending = None
        _activity().dequeue(self)
        if kind == TRANSCRIPTION:
            self._on_cancelled()
        else:
            self._on_tr_cancelled()

    def _launch_transcription(self, params: dict) -> None:
        self._thread = QThread(self)
        self._worker = TranscriptionWorker(params)
        self._worker.moveToThread(self._thread)

        self._thread.started.connect(self._worker.run)
        self._worker.status.connect(self._on_status)
        self._worker.progress.connect(self._on_progress)
        self._worker.text.connect(self._on_text)
        self._worker.audio.connect(self._on_audio)
        self._worker.language.connect(self._on_language)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)

        # "finished" no: `_on_finished` ripulisce da sé prima di avvisare, perché chi riceve
        # l'avviso può far partire subito la traduzione; un `_cleanup` dopo di lui
        # fermerebbe il thread della traduzione appena nato
        for sig in (self._worker.failed, self._worker.cancelled):
            sig.connect(self._cleanup)

        _activity().add(self._thread, TRANSCRIPTION)
        self._thread.start()

    def request_stop(self):
        """Cancella dall'esterno (es. closeEvent MainWindow)."""
        if self._pending is not None:
            self._cancel_pending()
        elif self._worker:
            self._worker.request_cancel()

    def detach_and_stop(self):
        """
        Da chiamare PRIMA di distruggere il widget con trascrizione in corso.
        Il QThread è figlio del widget: distruggerlo mentre gira causa il fatal
        Qt "QThread: Destroyed while thread is still running" (crash app).
        Qui lo riparentiamo all'applicazione e chiediamo il cancel cooperativo:
        il thread si autodistrugge quando il worker ritorna, senza bloccare la UI.
        """
        if self._pending is not None:          # in coda: non parte più
            _activity().dequeue(self)
            self._pending = None
        if self._thread is None:
            return
        t, w = self._thread, self._worker
        self._thread = None
        self._worker = None
        # Un segnale tardivo del worker non deve più raggiungere questo widget
        # (es. transcription_done su un progetto già chiuso).
        if self._translating:
            pairs = ((w.status, self._on_tr_status), (w.progress, self._on_tr_progress),
                     (w.progress, self._on_dl_progress),
                     (w.text, self._on_tr_text), (w.finished, self._on_tr_finished),
                     (w.failed, self._on_tr_failed), (w.cancelled, self._on_tr_cancelled))
            if hasattr(w, "downloaded"):
                pairs += ((w.downloaded, self._on_tr_downloaded),)
        else:
            pairs = ((w.status, self._on_status), (w.progress, self._on_progress),
                     (w.text, self._on_text), (w.audio, self._on_audio),
                     (w.language, self._on_language),
                     (w.finished, self._on_finished), (w.failed, self._on_failed),
                     (w.cancelled, self._on_cancelled))
        pairs += ((w.finished, self._cleanup), (w.failed, self._cleanup),
                  (w.cancelled, self._cleanup))
        with warnings.catch_warnings():
            # PySide6 avvisa (RuntimeWarning) se una connessione non esiste già più
            warnings.simplefilter("ignore", RuntimeWarning)
            for sig, slot in pairs:
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        w.request_cancel()
        if not t.isRunning():
            t.deleteLater()
            w.deleteLater()
            return
        t.setParent(None)   # niente parent: il teardown di Qt non lo distrugge mentre gira
        _DETACHED.append((t, w))
        t.quit()   # ha effetto quando worker.run ritorna al loop del thread
        t.finished.connect(lambda: _release_detached(t))

    def is_running(self) -> bool:
        """True se lavora o se è in coda per farlo."""
        return self._thread is not None or self._pending is not None

    def is_translating(self) -> bool:
        """True se il lavoro in corso (o in coda) è una traduzione."""
        return self.is_running() and self._translating

    # ---- Slots worker ----

    def _on_status(self, msg: str):
        self._append_log(msg)
        self._advance_phase(msg)

    def _on_progress(self, pct: float):
        now = time.monotonic()
        if self._speech is not None and _ETA_START < pct <= _ETA_END:
            self._last_block = (now, pct)       # ultimo blocco finito (per la velocità)
        self._show_progress(self._smooth.real(pct, now))
        if self._eta.update(pct, now) is not None:
            self._show_eta(now)

    def _learn_speed(self):
        """Velocità di questo Mac: dal primo blocco all'ultimo, sul parlato fatto."""
        if self._speech is not None and self._last_block is not None:
            t0, speech = self._speech
            t1, pct = self._last_block
            done = speech * (pct - _ETA_START) / (_ETA_END - _ETA_START)
            remember_speed(self._model, t1 - t0, done)
        self._speech = self._last_block = None

    def _on_audio(self, duration: float, speech: float):
        """Sta per cominciare il primo blocco: da qui la percentuale sale da sola."""
        now = time.monotonic()
        self._speech = (now, speech)
        self._smooth.expect(speech, expected_speed(self._model), now)

    def _on_language(self, code: str):
        self._language = code
        self.language_detected.emit(code)

    def _on_text(self, start: float, text: str):
        """Frase appena trascritta: nel log, col punto dell'audio (si vede che lavora)."""
        self._append_log(f"{audio_clock(start)}  {text}", "text")

    def _show_progress(self, pct: float):
        self.progress.setValue(int(pct * 1000))
        self._set_pct(int(pct * 100))

    def _tick(self):
        now = time.monotonic()
        if self._t_start is not None:
            self.elapsed_lbl.setText(elapsed_text(now - self._t_start))
        # durante la traduzione la percentuale è quella dei blocchi tradotti, non quella
        # (ferma) della trascrizione
        self._show_progress(self._tr_frac if self._translating else self._smooth.shown(now))
        self._show_eta(now)

    def _stop_clock(self, prefix: Optional[str] = None):
        """Ferma il tempo trascorso: con ``prefix`` resta la durata, altrimenti sparisce."""
        if self._t_start is not None and prefix:
            self.elapsed_lbl.setText(elapsed_text(time.monotonic() - self._t_start, prefix))
        else:
            self.elapsed_lbl.setText("")
        self._t_start = None

    def _show_eta(self, now: Optional[float] = None):
        left = self._eta.remaining(time.monotonic() if now is None else now)
        self.eta_lbl.setText("" if left is None else remaining_text(left))

    def _reset_eta(self):
        """Ferma il conteggio (fine, errore, annullamento o nuova trascrizione)."""
        self._eta = RemainingEstimate()
        self._smooth = SmoothProgress()
        self._eta_timer.stop()
        self.eta_lbl.setText("")

    def _on_finished(self, segments: list):
        self.progress.setValue(1000)
        self._set_pct(100)
        self._finish_phases()
        n = len(segments)
        self.title_lbl.setText(f"Completato — {n} sottotitoli trovati")
        self._set_note("")
        self._learn_speed()
        self._stop_clock("Completata in")
        self._reset_eta()
        self._append_log(f"--- Completato: {n} sottotitoli ---")
        self.stop_btn.setEnabled(False)
        self._cleanup()        # chi riceve il segnale può far partire subito la traduzione
        self.transcription_done.emit(segments, self._source_path)

    def _on_failed(self, err: str):
        self._freeze_phases()
        self.title_lbl.setText("Errore trascrizione")
        self._set_note(f"Errore: {err}")
        self._stop_clock()
        self._reset_eta()
        self._append_log(f"ERRORE: {err}")
        self.stop_btn.setVisible(False)
        self.home_btn.setVisible(True)
        self.transcription_failed.emit(err)

    def _on_cancelled(self):
        self._freeze_phases()
        self.progress.setValue(0)
        self._set_pct(0)
        self.title_lbl.setText("Trascrizione annullata")
        self._set_note("")
        self._stop_clock()
        self._reset_eta()
        self._append_log("--- Annullata ---")
        self.transcription_cancelled.emit()

    def _on_stop_clicked(self):
        """Click su Interrompi: chiede conferma (un click accidentale non perde il lavoro)."""
        if self.is_running():
            self._confirm_and_stop()
        else:
            self._on_stop()

    def _set_note(self, text: str):
        """Riga sotto il titolo: solo per avvisi, nascosta quando non c'è niente da dire."""
        self.status_lbl.setText(text)
        self.status_lbl.setVisible(bool(text))

    def _copy_log(self):
        QApplication.clipboard().setText(self.log.toPlainText())
        self._set_note("Log copiato negli appunti")

    def _on_escape(self):
        if self.is_running() and self.stop_btn.isEnabled():
            self._confirm_and_stop()

    def _confirm_and_stop(self):
        if self._translating:
            title = "Interrompere la traduzione?"
            text = ("La traduzione si ferma e si apre il progetto trascritto, nella lingua "
                    "del video. Le parti già tradotte restano pronte per la prossima volta.")
        else:
            title = "Interrompere la trascrizione?"
            text = ("La trascrizione in corso verrà annullata e il lavoro fatto finora "
                    "andrà perso.")
        ans = QMessageBox.question(self, title, text, QMessageBox.Yes | QMessageBox.No,
                                   QMessageBox.No)
        if ans == QMessageBox.Yes:
            self._on_stop()

    def _on_stop(self):
        if self._pending is not None:
            self._cancel_pending()
        elif self._worker and self._thread:
            self._worker.request_cancel()
            self.stop_btn.setEnabled(False)
            self._set_note("Annullamento in corso…")

    def _show_stop_button(self) -> None:
        """"Interrompi" al posto di "Torna alla Home" (nuova trascrizione o traduzione)."""
        self.home_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self._stop_kbd.setVisible(True)

    # ---- Traduzione ----

    def prepare_translation(self, source_path: str, summary: str) -> None:
        """Schermata per una traduzione chiesta dall'editor (nessuna trascrizione prima):
        si vede solo la fase della traduzione, che ``start_translation`` aggiunge."""
        self._source_path = source_path
        self._language = ""
        self.file_lbl.setText(Path(source_path).name if source_path else "")
        self.file_lbl.set_full_tooltip(source_path)
        self.cfg_lbl.setText(summary)
        self.log.clear()
        self._reset_phases()
        for row in self._phase_rows:
            row.setVisible(False)
        self._reset_eta()

    def start_translation(self, subs: list, *, model_path: Optional[Path],
                          subtitle_format: str, source_lang: str, target_lang: str,
                          glossary=()) -> None:
        """Traduce ``subs`` dopo la trascrizione, nella stessa schermata: una fase in più
        in fondo all'elenco e "· en → it" nel riepilogo. ``model_path`` None = il modello
        si scarica prima."""
        if self.is_running():
            return
        self._translating = True
        self._tr_frac = 0.0
        name = translation_phase_name(target_lang)
        row = _PhaseRow(name)
        self._phases_layout.addWidget(row)
        self._phase_rows.append(row)
        row.set_state(_PH_ACTIVE)
        self._phase_idx = len(self._phase_rows) - 1
        summary = self.cfg_lbl.full_text()
        langs = f"{source_lang} → {target_lang}"
        self.cfg_lbl.setText(f"{summary}  ·  {langs}" if summary else langs)
        self.title_lbl.setText(f"{name}…")
        self._set_note("")
        self.progress.setValue(0)
        self._set_pct(0)
        self._t_start = time.monotonic()
        self._tick()
        self._eta_timer.start()
        self._show_stop_button()
        self.stop_btn.setEnabled(True)
        self.stop_btn.setToolTip("Interrompi la traduzione  (Esc)")
        self._append_log(f"--- {name}: {len(subs)} sottotitoli ---")
        kw = dict(subs=list(subs), model_path=model_path, subtitle_format=subtitle_format,
                  source_lang=source_lang, target_lang=target_lang, glossary=tuple(glossary))
        if model_path is None:
            self._launch_download(kw)
        else:
            self._request(TRANSLATION, kw)

    def _translation_worker(self, kw: dict, **extra) -> "TranslationWorker":
        return TranslationWorker(
            kw["subs"], model_path=kw["model_path"], subtitle_format=kw["subtitle_format"],
            source_lang=kw["source_lang"], target_lang=kw["target_lang"],
            glossary=kw["glossary"],
            cache_dir=platform_support.app_cache_dir() / "translations", **extra)

    def _launch_download(self, kw: dict) -> None:
        """Scarica il modello di traduzione subito, fuori dalla coda: per minuti non
        occupa memoria, quindi non deve fermare le trascrizioni degli altri progetti né
        togliere Whisper. Finito il download, la traduzione chiede il suo turno."""
        self._download_kw = kw
        self._thread = QThread(self)
        self._worker = self._translation_worker(kw, download_only=True)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.status.connect(self._on_tr_status)
        self._worker.progress.connect(self._on_dl_progress)
        self._worker.downloaded.connect(self._on_tr_downloaded)
        self._worker.failed.connect(self._on_tr_failed)
        self._worker.cancelled.connect(self._on_tr_cancelled)
        for sig in (self._worker.failed, self._worker.cancelled):
            sig.connect(self._cleanup)
        _activity().add(self._thread, DOWNLOAD)
        self._thread.start()

    def _on_dl_progress(self, frac: float):
        self._tr_frac = max(0.0, min(1.0, float(frac)))
        self._show_progress(self._tr_frac)

    def _on_tr_downloaded(self, model_path) -> None:
        self._cleanup()
        kw, self._download_kw = self._download_kw, None
        kw["model_path"] = Path(model_path)
        self._last_model_path = kw["model_path"]
        self._tr_frac = 0.0
        self._show_progress(0.0)
        self._request(TRANSLATION, kw)

    def _launch_translation(self, kw: dict) -> None:
        import engine
        # Whisper lascia la memoria al modello di traduzione (un solo modello su 8 GB): qui,
        # quando la traduzione parte davvero, non prima di un'attesa in coda
        engine.release_model()
        self.title_lbl.setText(f"{self._phase_rows[-1].name}…")
        # la velocità vale per quel file di modello (il download è già finito)
        self._tr_info = (time.monotonic(), len(kw["subs"]), kw["model_path"])
        self._tr_cached = None
        self._thread = QThread(self)
        self._worker = self._translation_worker(kw)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.status.connect(self._on_tr_status)
        self._worker.progress.connect(self._on_tr_progress)
        self._worker.text.connect(self._on_tr_text)
        self._worker.finished.connect(self._on_tr_finished)
        self._worker.failed.connect(self._on_tr_failed)
        self._worker.cancelled.connect(self._on_tr_cancelled)
        for sig in (self._worker.finished, self._worker.failed, self._worker.cancelled):
            sig.connect(self._cleanup)
        _activity().add(self._thread, TRANSLATION)
        self._thread.start()

    def translation_model_path(self) -> Optional[Path]:
        """Il modello usato dall'ultima traduzione (None se non si sa)."""
        return self._last_model_path

    def _on_tr_status(self, msg: str):
        self._append_log(msg)
        self._phase_rows[-1].set_detail(msg)

    def _on_tr_progress(self, frac: float):
        self._tr_frac = max(0.0, min(1.0, float(frac)))
        if self._tr_cached is None:
            # il primo avanzamento è la parte trovata in cache, prima del modello
            self._tr_cached = self._tr_frac
        self._show_progress(self._tr_frac)

    def _on_tr_text(self, text: str):
        self._append_log(text, "text")

    def _end_translation(self):
        get = getattr(self._worker, "model_path", None)
        self._last_model_path = get() if callable(get) else None
        self._stop_clock()
        self._reset_eta()
        self._translating = False
        self._cleanup()

    def _on_tr_finished(self, subs: list):
        if self._tr_info is not None:
            t0, n, model_path = self._tr_info
            speed = translation_speed(time.monotonic() - t0, n, self._tr_cached or 0.0)
            if model_path is not None and speed is not None:
                QSettings("VideoSRT", "v2").setValue(speed_key(model_path), speed)
        self._tr_info = None
        self.progress.setValue(1000)
        self._set_pct(100)
        self._phase_rows[-1].set_state(_PH_DONE)
        self.title_lbl.setText(f"Completato — {len(subs)} sottotitoli tradotti")
        self._append_log(f"--- Tradotti: {len(subs)} sottotitoli ---")
        self.stop_btn.setEnabled(False)
        self._end_translation()
        self.translation_done.emit(subs)

    def _on_tr_failed(self, err: str):
        self._tr_info = None
        self._phase_rows[-1].set_state(_PH_PENDING)
        self._append_log(f"ERRORE traduzione: {err}")
        self._end_translation()
        self.translation_failed.emit(err)

    def _on_tr_cancelled(self):
        self._tr_info = None
        self._phase_rows[-1].set_state(_PH_PENDING)
        self._append_log("--- Traduzione annullata ---")
        self._end_translation()
        self.translation_cancelled.emit()

    def _apply_palette(self, _name=None):
        c = theme.c
        self._file_icon.setStyleSheet("background: transparent;")
        self._file_icon.setPixmap(icons.pixmap(
            "audio" if Path(self._source_path).suffix.lower() in SUPPORTED_AUDIO_EXTS
            else "video", theme.qcolor("dim"), 20))
        self.file_lbl.setStyleSheet(
            f"font-size: 15px; font-weight: 500; color: {c('text')}; background: transparent;"
        )
        mono = f"font-size: 12px; color: {c('dim')}; background: transparent;" \
               f" font-family: {theme.FONT_MONO};"
        self.cfg_lbl.setStyleSheet(mono)
        self.pct_lbl.setStyleSheet(
            f"color: {c('text')}; background: transparent; font-family: {theme.FONT_MONO};"
        )
        self._set_pct(self.progress.value() // 10)
        self.title_lbl.setStyleSheet(
            f"font-size: 20px; font-weight: 500; color: {c('text')}; background: transparent;"
        )
        self.status_lbl.setStyleSheet(
            f"font-size: 13px; color: {c('dim')}; background: transparent;"
        )
        for lbl in (self.eta_lbl, self.elapsed_lbl):
            lbl.setStyleSheet(
                f"font-size: 13px; color: {c('dim')}; background: transparent;"
                f" font-family: {theme.FONT_MONO};")
        self.progress.setStyleSheet(
            f"QProgressBar {{ background: {c('line')}; border: none; border-radius: 0; }}"
            f"QProgressBar::chunk {{ background: {c('acc')}; border-radius: 0; }}"
        )
        for row in self._phase_rows:
            row.apply_palette()
        self._stop_kbd.setStyleSheet(
            f"font-size: 11px; color: {c('err')}; background: transparent;"
            f" font-family: {theme.FONT_MONO};"
        )
        self._log_panel.setStyleSheet(
            f"QFrame#logPanel {{ background: {c('panel')}; border: none;"
            f" border-left: 1px solid {c('line')}; }}"
            f"QFrame#logHead {{ background: transparent; border: none;"
            f" border-bottom: 1px solid {c('line')}; }}"
        )
        self._log_header.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {c('text')}; background: transparent;"
        )
        self.log.setStyleSheet(
            f"QPlainTextEdit {{ font-family: {theme.FONT_MONO}; font-size: 12px;"
            f" background: transparent; border: none; padding: 10px 16px; color: {c('dim')}; }}"
        )

    def _cleanup(self):
        if self._thread is None:
            return
        t, w = self._thread, self._worker
        self._thread = None
        self._worker = None
        t.quit()
        # Attende la fine reale del thread prima di permettere un nuovo start():
        # senza wait, un riavvio rapido creerebbe due thread vivi insieme.
        # A questo punto worker.run è già ritornato (i segnali arrivano alla
        # fine), quindi l'attesa è in pratica immediata.
        if not t.wait(3000):
            # Fallback: sgancia e lascia che si autodistrugga (conta come lavoro in corso
            # finché non finisce: vedi _Activity)
            t.setParent(None)   # niente parent: il teardown di Qt non lo distrugge mentre gira
            _DETACHED.append((t, w))
            t.finished.connect(lambda: _release_detached(t))
            return
        _activity().remove(t)
        t.deleteLater()
        if w:
            w.deleteLater()
