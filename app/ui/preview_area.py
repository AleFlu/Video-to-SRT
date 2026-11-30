"""
preview_area.py — Zona alta dell'editor: monitor video + forma d'onda + trasporto.

Il monitor (sinistra, 452 px all'inizio) e la forma d'onda (destra) sono affiancati
quando il file è un video, separati da un bordo trascinabile (la larghezza si ricorda).
Con la timeline grande (``set_tall_timeline``) il monitor sta sopra e la forma d'onda
sotto, a tutta larghezza, per regolare i tempi con più precisione;
per un file solo audio il monitor si chiude e la forma d'onda occupa tutta la larghezza.
Senza media il monitor mostra "Nessun file caricato". Il video va a schermo intero con
i sottotitoli dal pulsante del trasporto o con un doppio clic (Esc, F o doppio clic per
uscire). I sottotitoli sul video hanno lo stesso disegno del video esportato
(``core.subtitle_render``): stesse proporzioni, posizione e a capo.

Layout:
  ┌────────────────┬──────────────────────────────────────┐
  │ monitor video  │ riga info (nome file · durata)  26px │
  │ (QStackedLayout│ righello 22 px                       │
  │  video / testo)│ forma d'onda                         │
  │ 452 px ⇔       │ corsia sottotitoli 52 px             │
  ├────────────────┴──────────────────────────────────────┤
  │ TransportBar (46 px)                                  │
  └───────────────────────────────────────────────────────┘
"""

from __future__ import annotations
import bisect
import logging
from pathlib import Path
from typing import List

from PySide6.QtCore import QEvent, QObject, Qt, QSettings, QSizeF, Signal
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLayout, QFrame,
    QSizePolicy, QSplitter, QStackedLayout, QGraphicsView, QGraphicsScene, QToolButton,
)

from core import subtitle_render
from core.subtitle_model import Subtitle
from core.word_timing import active_word, word_spans
from core.audio_player import AudioPlayer
from core.constants import SUPPORTED_VIDEO_EXTS
from ui.waveform_widget import WaveformWidget
from ui.transport_bar import TransportBar, _ms_to_full_label
from ui import icons, theme
from ui.widgets import ElidedLabel
import platform_support

logger = logging.getLogger(__name__)


# Pagine del monitor
_MONITOR_VIDEO   = 0
_MONITOR_MESSAGE = 1

# Misure del mockup (larghezza iniziale del monitor: si allarga trascinando il bordo)
MONITOR_WIDTH = 452
MONITOR_MIN_WIDTH = 240
_SETTINGS_MONITOR_W = "workspace/monitor_width"
TOP_ZONE_HEIGHT = 286
# Timeline grande: percentuale dell'altezza per il monitor (il resto alla forma d'onda)
TALL_MONITOR_SHARE = 40
_INFO_LINE_HEIGHT = 26

# Modalità del monitor
MODE_EMPTY = "empty"   # nessun media: monitor con "Nessun file caricato"
MODE_VIDEO = "video"   # video: monitor e forma d'onda affiancati
MODE_AUDIO = "audio"   # solo audio: il monitor si chiude

_EMPTY_TEXT = "Nessun file caricato"


def _is_video(path: str) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_VIDEO_EXTS


def monitor_mode(media_path: str, video_available: bool) -> str:
    """
    Decide come mostrare il monitor per `media_path`: vuoto (nessun media),
    video (monitor + forma d'onda) oppure audio (monitor chiuso). Un video senza
    uscita video disponibile (modulo multimediale assente) vale come solo audio.
    """
    if not media_path:
        return MODE_EMPTY
    if _is_video(media_path) and video_available:
        return MODE_VIDEO
    return MODE_AUDIO


class _CornerPlacer(QObject):
    """Tiene ``child`` nell'angolo in basso a destra di ``parent`` (anche ridimensionando)."""

    def __init__(self, parent: QWidget, child: QWidget, margin: int):
        super().__init__(parent)
        self._parent, self._child, self._margin = parent, child, margin
        parent.installEventFilter(self)
        self.place()

    def place(self) -> None:
        m = self._margin
        self._child.move(self._parent.width() - self._child.width() - m,
                         self._parent.height() - self._child.height() - m)
        self._child.raise_()

    def eventFilter(self, obj, event):  # noqa: N802 (override Qt)
        if obj is self._parent and event.type() in (QEvent.Resize, QEvent.Show,
                                                    QEvent.LayoutRequest):
            self.place()
        return False


class PreviewArea(QWidget):
    """Zona preview: monitor video + forma d'onda affiancati, poi la transport bar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self.player = AudioPlayer(self)

        # Sottotitoli correnti per l'overlay video
        self._overlay_subs: List[Subtitle] = []
        self._overlay_index: list = []    # [(start, end, testo, parole)] ordinati per start
        self._caption = subtitle_render.caption_style(None)
        self._overlay_starts: list = []
        self._media_path: str = ""
        self._mode: str = MODE_EMPTY
        self._subtitle_overlay = None   # impostato da _build_video_widget
        self._video_player_view: _VideoPlayerView | None = None   # idem

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ── Zona alta: monitor | colonna forma d'onda (bordo trascinabile) ─────
        top = QSplitter(Qt.Horizontal)
        top.setObjectName("previewSplit")
        top.setChildrenCollapsible(False)
        top.setHandleWidth(5)
        top.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._top_split = top

        # Monitor: cornice 452 px (padding 12) con il riquadro scuro da 1 px di linea
        self._monitor = QFrame()
        self._monitor.setObjectName("previewMonitor")
        mon_lay = QVBoxLayout(self._monitor)
        mon_lay.setContentsMargins(12, 12, 12, 12)
        mon_lay.setSpacing(0)
        mon_lay.setSizeConstraint(QLayout.SetNoConstraint)
        self._monitor.setMinimumWidth(MONITOR_MIN_WIDTH)

        self._monitor_box = QFrame()
        self._monitor_box.setObjectName("previewMonitorBox")
        box_lay = QStackedLayout(self._monitor_box)
        box_lay.setContentsMargins(1, 1, 1, 1)
        self._monitor_stack = box_lay

        self._video_widget = self._build_video_widget()
        box_lay.addWidget(self._video_widget)               # 0: video

        self._monitor_msg = QLabel(_EMPTY_TEXT)
        self._monitor_msg.setAlignment(Qt.AlignCenter)
        self._monitor_msg.setWordWrap(True)
        box_lay.addWidget(self._monitor_msg)                # 1: testo (vuoto / errore)
        mon_lay.addWidget(self._monitor_box, 1)
        top.addWidget(self._monitor)

        # Schermo intero: pulsante nell'angolo in basso a destra del video
        self.monitor_fullscreen_btn = QToolButton(self._monitor_box)
        self.monitor_fullscreen_btn.setObjectName("monitorFullscreen")
        self.monitor_fullscreen_btn.setToolTip(
            "Video a schermo intero con i sottotitoli (Esc per uscire)")
        self.monitor_fullscreen_btn.setAccessibleName("Video a schermo intero")
        self.monitor_fullscreen_btn.setFixedSize(30, 30)
        self.monitor_fullscreen_btn.setCursor(Qt.PointingHandCursor)
        self.monitor_fullscreen_btn.clicked.connect(self.enter_fullscreen)
        self._corner = _CornerPlacer(self._monitor_box, self.monitor_fullscreen_btn, 8)

        # Collega il player al video item UNA SOLA VOLTA durante costruzione
        if self._video_player_view is not None:
            try:
                self.player._player.setVideoOutput(self._video_player_view.video_item())
            except Exception:  # noqa: BLE001
                logger.warning("Collegamento uscita video fallito", exc_info=True)

        # Colonna destra: riga info (26 px) + forma d'onda (righello, onda, corsia)
        right = QWidget()
        right.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)

        self._info_bar = QFrame()
        self._info_bar.setObjectName("previewInfo")
        info_lay = QHBoxLayout(self._info_bar)
        info_lay.setContentsMargins(12, 0, 12, 0)
        info_lay.setSpacing(12)
        info_lay.setSizeConstraint(QLayout.SetNoConstraint)
        self._info_bar.setFixedHeight(_INFO_LINE_HEIGHT)

        self.file_lbl = ElidedLabel("")
        self.file_lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        info_lay.addWidget(self.file_lbl, 1)

        self.duration_lbl = QLabel("durata " + _ms_to_full_label(0))
        self.duration_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        info_lay.addWidget(self.duration_lbl)
        right_lay.addWidget(self._info_bar)

        self.waveform = WaveformWidget()
        self.waveform.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        right_lay.addWidget(self.waveform, 1)
        right.setMinimumWidth(320)
        top.addWidget(right)
        top.setStretchFactor(0, 0)
        top.setStretchFactor(1, 1)
        top.setSizes([self._saved_monitor_width(), 10_000])
        top.splitterMoved.connect(self._on_monitor_resized)

        layout.addWidget(top, 1)

        # ── Transport bar (46 px, con il proprio bordo inferiore) ──────────────
        self.transport = TransportBar()
        self.transport.bind_player(self.player)
        self.transport.fullscreen_requested.connect(self.enter_fullscreen)
        layout.addWidget(self.transport)
        self._fullscreen: _FullscreenVideo | None = None
        if self._video_player_view is not None:
            self._video_player_view.double_clicked.connect(self.enter_fullscreen)

        # ── Wiring player ──────────────────────────────────────────────────────
        self.player.duration_changed.connect(self._on_duration)
        # seeked arriva prima di position_changed: la forma d'onda sa che è un seek
        # esplicito (riattiva l'auto-scroll, niente salto della vista per un click)
        self.player.seeked.connect(self.waveform.on_seeked)
        self.player.position_changed.connect(self.waveform.set_position)
        self.player.duration_changed.connect(self.waveform.set_duration)
        self.player.source_ready.connect(self._on_source_ready)
        self.waveform.seek_requested.connect(self.player.seek)
        # Errori di caricamento/decodifica: mai uno schermo nero muto
        self.player.error_occurred.connect(self._on_player_error)

        # Aggiorna overlay sottotitoli ad ogni tick player
        self.player.position_changed.connect(self._update_subtitle_overlay)

        self._set_mode(MODE_EMPTY)
        self._apply_palette()
        # Metodo bound (non lambda): si auto-disconnette quando il widget viene distrutto
        theme.MANAGER.theme_changed.connect(self._apply_palette)

    def sizeHint(self):  # noqa: N802 (override Qt)
        from PySide6.QtCore import QSize
        return QSize(900, TOP_ZONE_HEIGHT + self.transport.height())

    # ── Modalità del monitor ───────────────────────────────────────────────────

    @property
    def mode(self) -> str:
        """Modalità corrente: "empty", "video" o "audio" (vedi `monitor_mode`)."""
        return self._mode

    def _set_mode(self, mode: str):
        """Applica la modalità: audio chiude il monitor, gli altri casi lo mostrano."""
        self._mode = mode
        self._monitor.setVisible(mode != MODE_AUDIO)
        can_fullscreen = mode == MODE_VIDEO and self._video_player_view is not None
        self.transport.set_fullscreen_available(can_fullscreen)
        self.monitor_fullscreen_btn.setVisible(can_fullscreen)
        if can_fullscreen:
            self._corner.place()
        if mode == MODE_VIDEO and self._qvideo_widget is not None:
            self._monitor_stack.setCurrentIndex(_MONITOR_VIDEO)
        else:
            self._monitor_msg.setText(_EMPTY_TEXT)
            self._monitor_stack.setCurrentIndex(_MONITOR_MESSAGE)

    # ── Tema ─────────────────────────────────────────────────────────────────

    def _apply_palette(self, _name=None):
        c = theme.c
        self._monitor.setStyleSheet(
            f"QFrame#previewMonitor {{ background: {c('bg')};"
            f" border: none; border-right: 1px solid {c('line')}; }}"
            f"QFrame#previewMonitorBox {{ background: {c('video_bg')};"
            f" border: 1px solid {c('line')}; }}"
        )
        # sul video (scuro in entrambi i temi): fondo semitrasparente, icona chiara
        self.monitor_fullscreen_btn.setIcon(
            QIcon(icons.pixmap("fullscreen", theme.qcolor("overlay_fg"), 16)))
        self.monitor_fullscreen_btn.setStyleSheet(
            f"QToolButton#monitorFullscreen {{ background: {c('overlay_bg')};"
            f" border: 1px solid {c('overlay_bg')}; border-radius: 6px; }}"
            f"QToolButton#monitorFullscreen:hover {{ border-color: {c('overlay_fg')}; }}")
        self._top_split.setStyleSheet(
            f"QSplitter#previewSplit::handle {{ background: {c('bg')}; }}"
            f"QSplitter#previewSplit::handle:hover {{ background: {c('line_2')}; }}"
        )
        self._monitor_msg.setStyleSheet(
            f"color: {c('dim')}; font-size: 13px; background: transparent; border: none;"
        )
        self._info_bar.setStyleSheet(
            f"QFrame#previewInfo {{ background: {c('bg')}; border: none;"
            f" border-bottom: 1px solid {c('line')}; }}"
        )
        self.duration_lbl.setStyleSheet(
            f"color: {c('dim')}; font-size: 11px; background: transparent;"
            f" font-family: {theme.FONT_MONO};"
        )
        self._style_file_lbl()

    def _style_file_lbl(self, error: bool = False):
        self.file_lbl.setStyleSheet(
            f"color: {theme.c('err' if error else 'dim')}; font-size: 12px;"
            " background: transparent;"
        )

    def _on_player_error(self, msg: str):
        """Mostra l'errore del player; nel monitor resta un messaggio al posto del video."""
        logger.warning("Errore player: %s", msg)
        text = f"Impossibile riprodurre il file: {msg}" if msg else "Impossibile riprodurre il file"
        self.file_lbl.setText(text)
        self.file_lbl.set_full_tooltip(f"{text}\n{self._media_path}")
        self._style_file_lbl(error=True)
        if self._mode == MODE_VIDEO:
            self._monitor_msg.setText(
                "Anteprima video non disponibile per questo formato.\n"
                "I sottotitoli restano modificabili."
            )
            self._monitor_stack.setCurrentIndex(_MONITOR_MESSAGE)

    # ── Build video widget ─────────────────────────────────────────────────────

    def _build_video_widget(self) -> QWidget:
        """
        Crea un VideoPlayerView (QGraphicsView + QGraphicsVideoItem).

        Su macOS QVideoWidget usa NSView nativa che si renderizza sopra qualsiasi
        widget Qt — nessun overlay è possibile. QGraphicsVideoItem invece è
        renderizzato interamente da Qt, quindi QGraphicsTextItem/paintEvent
        sopra di esso funziona correttamente.

        Il QMediaPlayer viene collegato a QGraphicsVideoItem come output.
        """
        try:
            from PySide6.QtMultimediaWidgets import QGraphicsVideoItem  # noqa: F401 (verifica disponibilità)

            view = _VideoPlayerView()
            view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

            # _qvideo_widget è usato da load_media() per setVideoOutput
            # qui usiamo il QGraphicsVideoItem come output
            self._qvideo_widget = view   # segnala "video disponibile"
            self._video_player_view = view
            self._subtitle_overlay = view   # stessa API: set_text()
            return view

        except ImportError:
            self._qvideo_widget = None
            self._subtitle_overlay = None
            self._video_player_view = None
            placeholder = QLabel(
                "Anteprima video non disponibile\n(modulo PySide6 QtMultimediaWidgets assente)"
            )
            placeholder.setAlignment(Qt.AlignCenter)
            placeholder.setStyleSheet(
                f"color: {theme.c('muted')}; background: {theme.c('surface')};"
            )
            return placeholder
        except Exception:  # noqa: BLE001
            logger.exception("Creazione del widget video fallita")
            self._qvideo_widget = None
            self._subtitle_overlay = None
            self._video_player_view = None
            placeholder = QLabel("Errore nell'inizializzazione dell'anteprima video\n(vedi il file di log)")
            placeholder.setAlignment(Qt.AlignCenter)
            placeholder.setStyleSheet(
                f"color: {theme.c('muted')}; background: {theme.c('surface')};"
            )
            return placeholder

    # ── API pubblica ───────────────────────────────────────────────────────────

    def load_media(self, file_path: str):
        """
        Carica un file media nel player.
        Video → monitor e forma d'onda affiancati; solo audio → il monitor si chiude.
        """
        self.exit_fullscreen()
        self.waveform.reset()
        self._set_overlay_subs([])
        if self._subtitle_overlay is not None:
            self._subtitle_overlay.set_text("")
        self._media_path = file_path
        self._style_file_lbl()
        self.file_lbl.setText(Path(file_path).name)
        self.file_lbl.set_full_tooltip(file_path)
        self.player.load(file_path)
        if platform_support.IS_WIN and self._video_player_view is not None:
            # Su Windows l'uscita video va ricollegata a ogni caricamento
            try:
                self.player._player.setVideoOutput(self._video_player_view.video_item())
            except Exception:  # noqa: BLE001
                logger.warning("Ricollegamento uscita video fallito", exc_info=True)

        self._set_mode(monitor_mode(file_path, self._qvideo_widget is not None))
        # La forma d'onda c'è sempre, anche per i video (picchi a blocchi, memoria limitata)
        self.waveform.load_audio(file_path)

    def clear_media(self):
        """Nessun media associato al progetto: svuota player, waveform e overlay."""
        self.exit_fullscreen()
        self.waveform.reset()
        self._set_overlay_subs([])
        if self._subtitle_overlay is not None:
            self._subtitle_overlay.set_text("")
        self.player.unload()
        self._media_path = ""
        self.file_lbl.setText("")
        self.file_lbl.set_full_tooltip("")
        self._style_file_lbl()
        self.duration_lbl.setText("durata " + _ms_to_full_label(0))
        self.waveform.show_message("")
        self._set_mode(MODE_EMPTY)

    def _set_overlay_subs(self, subs: List[Subtitle]):
        self._overlay_subs = list(subs)
        self._overlay_index = sorted(
            ((s.start, s.end, s.text.strip(), word_spans(s)) for s in self._overlay_subs),
            key=lambda e: (e[0], e[1]))
        self._overlay_starts = [e[0] for e in self._overlay_index]

    def set_caption_style(self, key: str) -> None:
        """Stile dei sottotitoli sul video (``core.subtitle_render.CAPTION_STYLES``), uguale
        a quello del video esportato."""
        self._caption = subtitle_render.caption_style(key)
        for view in (self._video_player_view, self._subtitle_overlay):
            if view is not None:
                view.set_caption_style(self._caption)
        self._update_subtitle_overlay(self.player.position())

    def set_subtitles(self, subs: List[Subtitle], severity: List[str]):
        self._set_overlay_subs(subs)
        self.waveform.set_subtitles(subs, severity)
        # Aggiorna subito l'overlay alla posizione corrente
        self._update_subtitle_overlay(self.player.position())

    def set_selected_row(self, row: int):
        self.waveform.set_selected_row(row)

    # ── Slots player ───────────────────────────────────────────────────────────

    # ── Monitor: larghezza e schermo intero ────────────────────────────────────

    @staticmethod
    def _saved_monitor_width() -> int:
        width = QSettings("VideoSRT", "v2").value(_SETTINGS_MONITOR_W, MONITOR_WIDTH)
        try:
            return max(MONITOR_MIN_WIDTH, int(width))
        except (TypeError, ValueError):
            return MONITOR_WIDTH

    def _on_monitor_resized(self, *_):
        if not self.is_tall_timeline():      # in verticale le misure sono altezze
            QSettings("VideoSRT", "v2").setValue(_SETTINGS_MONITOR_W, self._monitor.width())

    # ── Timeline grande ────────────────────────────────────────────────────────

    def is_tall_timeline(self) -> bool:
        return self._top_split.orientation() == Qt.Vertical

    def set_tall_timeline(self, on: bool) -> None:
        """Monitor sopra e forma d'onda a tutta larghezza sotto (come la pagina di
        montaggio di un programma video), oppure affiancati (normale)."""
        if bool(on) == self.is_tall_timeline():
            return
        top = self._top_split
        if on:
            top.setOrientation(Qt.Vertical)
            top.setStretchFactor(0, 2)
            top.setStretchFactor(1, 3)
            top.setSizes([TALL_MONITOR_SHARE, 100 - TALL_MONITOR_SHARE])  # proporzioni
        else:
            top.setOrientation(Qt.Horizontal)
            top.setStretchFactor(0, 0)
            top.setStretchFactor(1, 1)
            top.setSizes([self._saved_monitor_width(), 10_000])
        self.transport.set_tall_checked(bool(on))

    def is_fullscreen(self) -> bool:
        return self._fullscreen is not None

    def enter_fullscreen(self):
        """Video a schermo intero con i sottotitoli (Esc, F o doppio clic per uscire)."""
        if self._fullscreen is not None or self._mode != MODE_VIDEO \
                or self._video_player_view is None:
            return
        fs = _FullscreenVideo(self.player)
        fs.closed.connect(self._exit_fullscreen)
        self._fullscreen = fs
        self._switch_video_output(fs.view)
        fs.showFullScreen()
        fs.activateWindow()
        fs.setFocus()

    def exit_fullscreen(self):
        if self._fullscreen is not None:
            self._fullscreen.close()

    def _exit_fullscreen(self):
        fs, self._fullscreen = self._fullscreen, None
        if self._video_player_view is not None:
            self._switch_video_output(self._video_player_view)
        if fs is not None:
            fs.deleteLater()
        win = self.window()
        win.activateWindow()
        win.raise_()

    def _switch_video_output(self, view: "_VideoPlayerView"):
        """Sposta l'uscita video (e l'overlay) su `view`; in pausa ridisegna il fotogramma."""
        self._subtitle_overlay = view
        view.set_caption_style(self._caption)
        try:
            self.player._player.setVideoOutput(view.video_item())
        except Exception:  # noqa: BLE001
            logger.warning("Cambio dell'uscita video fallito", exc_info=True)
        if not self.player.is_playing() and self.player.is_ready():
            self.player._player.setPosition(self.player.position())
        self._update_subtitle_overlay(self.player.position())

    def _on_source_ready(self):
        self.waveform.set_duration(self.player.duration())

    def _on_duration(self, ms: int):
        self.duration_lbl.setText("durata " + _ms_to_full_label(ms))

    def _update_subtitle_overlay(self, ms: int):
        """
        Aggiorna il testo dell'overlay in base alla posizione corrente.
        Attivo solo quando nel monitor è visibile il video.
        """
        if self._subtitle_overlay is None:
            return
        if self._mode != MODE_VIDEO or self._monitor_stack.currentIndex() != _MONITOR_VIDEO:
            return

        pos_s = ms / 1000.0
        text, active = "", -1
        i = bisect.bisect_right(self._overlay_starts, pos_s) - 1
        for j in range(i, max(-1, i - 3), -1):   # O(log N); tollera sovrapposizioni
            start, end, txt, spans = self._overlay_index[j]
            if start <= pos_s <= end:
                text = txt
                if self._caption.highlight:
                    active = max(0, active_word(spans, pos_s))
                break

        self._subtitle_overlay.set_text(text, active)

    # ── Utility ────────────────────────────────────────────────────────────────


class _VideoPlayerView(QGraphicsView):
    """
    Player video con overlay sottotitoli basato su QGraphicsView + QGraphicsVideoItem.

    QGraphicsVideoItem è renderizzato interamente da Qt (non NSView nativa),
    quindi qualsiasi QGraphicsItem disegnato sopra di esso è visibile.
    Il testo del sottotitolo viene disegnato direttamente nel paintEvent
    della view, sopra la scena video.
    """

    double_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

        self._subtitle_text = ""
        self._active_word = -1
        self._caption = subtitle_render.caption_style(None)

        # Scena e item video
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._vitem = QGraphicsVideoItem()
        self._scene.addItem(self._vitem)
        # La risoluzione del video arriva dopo il caricamento: il sottotitolo va ridisegnato
        self._vitem.nativeSizeChanged.connect(lambda _size: self.viewport().update())

        # Stile view: niente bordi, sfondo "video" (nero in entrambi i temi)
        self._apply_palette()
        theme.MANAGER.theme_changed.connect(self._apply_palette)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.Antialiasing)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # Solo visualizzazione: nessuna fermata di Tab (i comandi sono nel trasporto)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("Anteprima video")

    def _apply_palette(self, _name=None):
        self.setStyleSheet(f"background: {theme.c('video_bg')}; border: none;")

    def video_item(self):
        """Restituisce il QGraphicsVideoItem da passare a setVideoOutput()."""
        return self._vitem

    def set_text(self, text: str, active: int = -1):
        """Aggiorna il testo del sottotitolo overlay e la parola evidenziata (-1 nessuna)."""
        if text != self._subtitle_text or active != self._active_word:
            self._subtitle_text = text
            self._active_word = active
            self.viewport().update()

    def set_caption_style(self, caption: "subtitle_render.CaptionStyle"):
        if caption != self._caption:
            self._caption = caption
            self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_video()

    def mouseDoubleClickEvent(self, event):  # noqa: N802 (override Qt)
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _fit_video(self):
        """Adatta il QGraphicsVideoItem alle dimensioni correnti della view."""
        vp = self.viewport()
        w, h = vp.width(), vp.height()
        if w <= 0 or h <= 0:
            return
        self._vitem.setSize(QSizeF(w, h))
        self._vitem.setPos(0, 0)
        self.setSceneRect(0, 0, w, h)

    def frame_size(self) -> tuple:
        """Risoluzione originale del video, come si vede (0, 0 se non è ancora nota)."""
        size = self._vitem.nativeSize()
        if not size.isValid() or size.width() <= 0 or size.height() <= 0:
            return (0, 0)
        return (round(size.width()), round(size.height()))

    def paintEvent(self, event):
        # Prima disegna il video (la scena)
        super().paintEvent(event)
        if not self._subtitle_text:
            return
        # Poi il sottotitolo, con lo stesso disegno del video esportato (core.subtitle_render)
        vp = self.viewport()
        p = QPainter(vp)
        try:
            subtitle_render.paint_on_view(p, self._subtitle_text, vp.width(), vp.height(),
                                          self.frame_size(), self._caption, self._active_word)
        finally:
            p.end()


class _FullscreenVideo(QWidget):
    """
    Finestra a schermo intero: solo il video con i sottotitoli, su fondo nero.
    Esc, F o doppio clic chiudono; Spazio play/pausa; ←/→ ±1 s.
    """

    closed = Signal()

    def __init__(self, player: AudioPlayer):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("Video → SRT — schermo intero")
        self.setAccessibleName("Video a schermo intero")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"background: {theme.c('video_bg')};")
        self._player = player
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = _VideoPlayerView()
        self.view.double_clicked.connect(self.close)
        lay.addWidget(self.view)
        self.setFocusPolicy(Qt.StrongFocus)

    def keyPressEvent(self, event):  # noqa: N802 (override Qt)
        key = event.key()
        if key in (Qt.Key_Escape, Qt.Key_F):
            self.close()
        elif key == Qt.Key_Space:
            self._player.toggle_play_pause()
        elif key in (Qt.Key_Left, Qt.Key_Right):
            self._player.seek_relative(-1000 if key == Qt.Key_Left else 1000)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def closeEvent(self, event):  # noqa: N802 (override Qt)
        super().closeEvent(event)
        self.closed.emit()
