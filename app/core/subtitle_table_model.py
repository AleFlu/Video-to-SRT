"""
subtitle_table_model.py — QAbstractTableModel per i sottotitoli.

Colonne:
  0: # (indice, read-only)
  1: Start (mm:ss.ms — editabile)
  2: End   (mm:ss.ms — editabile)
  3: Durata (calcolata, read-only)
  4: CPS (caratteri/secondo, read-only, warning se > 20)
  5: Testo (editabile)

Segnala come "problematici" (tint rosso/giallo) i sottotitoli che:
  - overlap col successivo
  - end <= start
  - CPS > max_cps (troppo veloci da leggere)
  - durata < min_duration_s
Le soglie sono quelle della configurazione corrente (core.transcription_config,
predefinite MAX_CPS / WARN_CPS / MIN_SUBTITLE_DURATION): dopo un cambio di
configurazione `refresh_checks()` aggiorna colori e avvisi.
"""

from __future__ import annotations
import math
import re
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import (
    Qt, QAbstractTableModel, QModelIndex, Signal
)
from PySide6.QtGui import QColor, QBrush

from core.constants import MAX_CPS, WARN_CPS, MIN_SUBTITLE_DURATION  # noqa: F401 — riesportate
from core.subtitle_model import Subtitle
from core.transcription_config import active_readability

# Alias storico (usato da codice esistente)
MIN_DURATION = MIN_SUBTITLE_DURATION

# ---- Colori ----
# Colori predefiniti, usati finché non viene iniettato un provider diverso
# con set_color_provider() (es. collegato ai token del tema).
DEFAULT_COLORS: Dict[str, QColor] = {
    "row_error_bg":   QColor(231, 76, 60, 40),
    "row_warning_bg": QColor(243, 156, 18, 30),
    "cps_error_fg":   QColor("#ff6b6b"),
    "cps_warning_fg": QColor("#f39c12"),
    "index_fg":       QColor("#6a6a7a"),
}

ColorProvider = Callable[[str], Optional[QColor]]


def default_color_provider(name: str) -> Optional[QColor]:
    """Provider di default: restituisce i colori di DEFAULT_COLORS."""
    return DEFAULT_COLORS.get(name)

# ---- Codici dei problemi ----
ISSUE_END_BEFORE_START = "end_before_start"
ISSUE_TOO_SHORT = "too_short"
ISSUE_TOO_FAST = "too_fast"
ISSUE_OVERLAP = "overlap"
ISSUE_EMPTY = "empty"

# Codici che rendono la riga un errore (gli altri sono avvisi)
ERROR_ISSUE_CODES = frozenset({ISSUE_END_BEFORE_START, ISSUE_OVERLAP, ISSUE_EMPTY})


# ---- Parsing timestamp ----
def parse_timestamp(text: str) -> Optional[float]:
    """
    Parsa formati ammessi:
      - HH:MM:SS.mmm  /  HH:MM:SS,mmm
      - MM:SS.mmm
      - 12.345 (secondi)
      - 12,345
    Ritorna None se non parsabile, negativo, nan o infinito.
    """
    if text is None:
        return None
    s = text.strip().replace(",", ".")

    # HH:MM:SS.mmm
    m = re.match(r"^(\d+):(\d{1,2}):(\d{1,2})\.(\d{1,3})$", s)
    if m:
        h, mnt, sec, ms = m.groups()
        ms_padded = (ms + "000")[:3]
        return int(h) * 3600 + int(mnt) * 60 + int(sec) + int(ms_padded) / 1000.0

    # MM:SS.mmm
    m = re.match(r"^(\d{1,2}):(\d{1,2})\.(\d{1,3})$", s)
    if m:
        mnt, sec, ms = m.groups()
        ms_padded = (ms + "000")[:3]
        return int(mnt) * 60 + int(sec) + int(ms_padded) / 1000.0

    # MM:SS
    m = re.match(r"^(\d{1,2}):(\d{1,2})$", s)
    if m:
        mnt, sec = m.groups()
        return int(mnt) * 60 + int(sec)

    # secondi in decimale
    try:
        value = float(s)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def format_timestamp(seconds: float) -> str:
    """Formato editabile compatto: MM:SS.mmm o HH:MM:SS.mmm."""
    if seconds < 0:
        seconds = 0.0
    total_ms = round(seconds * 1000)
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}.{ms:03d}"


# ---- Colonne ----
COL_INDEX = 0
COL_START = 1
COL_END   = 2
COL_DUR   = 3
COL_CPS   = 4
COL_TEXT  = 5
COL_SOURCE = 6   # "Originale": testo prima della traduzione (sola lettura)

COLUMN_HEADERS = ["#", "Inizio", "Fine", "Durata", "CPS", "Testo", "Originale"]


class SubtitleTableModel(QAbstractTableModel):
    """Modello Qt per la lista di Subtitle. Editing + validazione + flag issues."""

    # Emesso quando i dati cambiano in modo rilevante per il salvataggio
    dataModified = Signal()

    def __init__(self, subtitles: List[Subtitle] | None = None, parent=None):
        super().__init__(parent)
        self._subs: List[Subtitle] = list(subtitles) if subtitles else []
        self._edit_handler = None  # Callable[[row, col, value], bool]
        self._color_provider: ColorProvider = default_color_provider
        self._speaker_names: Dict[str, str] = {}   # {"1": "Nico"}: nomi dati alle voci

    # ---- API ----
    def subtitles(self) -> List[Subtitle]:
        return self._subs

    def set_subtitles(self, subs: List[Subtitle]):
        self.beginResetModel()
        self._subs = list(subs)
        self.endResetModel()
        self.dataModified.emit()

    # ---- Voci (chi parla) ----
    def speaker_names(self) -> Dict[str, str]:
        return dict(self._speaker_names)

    def set_speaker_names(self, names: Optional[Dict[str, str]]) -> None:
        """Nomi delle voci (usato al caricamento e dai QUndoCommand dei nomi)."""
        self._speaker_names = {str(k): str(v) for k, v in (names or {}).items() if v}
        if self._subs:
            self.dataChanged.emit(self.index(0, COL_TEXT),
                                  self.index(len(self._subs) - 1, COL_TEXT),
                                  [Qt.DisplayRole])
        self.dataModified.emit()

    def speaker_label(self, code: str) -> str:
        return self._speaker_names.get(code) or f"Persona {code}"

    def speakers_used(self) -> List[str]:
        """Voci presenti nei sottotitoli, in ordine di codice."""
        found = {c for s in self._subs for c in s.speakers}
        return sorted(found, key=lambda c: (len(c), c))

    def speaker_tag(self, row: int) -> str:
        """Nomi di chi parla nella riga ("Nico", "Nico / Ema"); "" se non noto."""
        sub = self.subtitle_at(row)
        if sub is None or not sub.speakers:
            return ""
        return " / ".join(self.speaker_label(c) for c in sub.speakers)

    def subtitle_at(self, row: int) -> Optional[Subtitle]:
        if 0 <= row < len(self._subs):
            return self._subs[row]
        return None

    def replace_subtitle(self, row: int, sub: Subtitle):
        """Sostituzione diretta, bypassando setData (usato dai QUndoCommand)."""
        if 0 <= row < len(self._subs):
            self._subs[row] = sub
            top = self.index(row, 0)
            bot = self.index(row, self.columnCount() - 1)
            self.dataChanged.emit(top, bot, [Qt.DisplayRole, Qt.EditRole])
            # La modifica può aver impattato le righe adiacenti (overlap)
            self._emit_adjacent(row)
            self.dataModified.emit()

    def insert_subtitle(self, row: int, sub: Subtitle):
        self.beginInsertRows(QModelIndex(), row, row)
        self._subs.insert(row, sub)
        self.endInsertRows()
        self._emit_adjacent(row)
        self.dataModified.emit()

    def remove_subtitle(self, row: int):
        if not (0 <= row < len(self._subs)):
            return
        self.beginRemoveRows(QModelIndex(), row, row)
        self._subs.pop(row)
        self.endRemoveRows()
        self._emit_adjacent(row)
        self.dataModified.emit()

    def refresh_checks(self):
        """Ricalcola colori e avvisi di tutte le righe (es. dopo un cambio dei limiti)."""
        if self._subs:
            top = self.index(0, 0)
            bot = self.index(len(self._subs) - 1, self.columnCount() - 1)
            self.dataChanged.emit(top, bot, [Qt.BackgroundRole, Qt.ForegroundRole,
                                             Qt.ToolTipRole])

    def _emit_adjacent(self, row: int):
        """Forza il refresh delle righe adiacenti (per overlap warnings)."""
        for r in (row - 1, row + 1):
            if 0 <= r < len(self._subs):
                top = self.index(r, 0)
                bot = self.index(r, self.columnCount() - 1)
                self.dataChanged.emit(top, bot, [Qt.BackgroundRole, Qt.ToolTipRole])

    # ---- Problems detection ----
    def row_issue_codes(self, row: int) -> list[str]:
        """Codici dei problemi della riga (vedi costanti ISSUE_*), in ordine stabile."""
        if not (0 <= row < len(self._subs)):
            return []
        codes: list[str] = []
        sub = self._subs[row]
        limits = active_readability()

        if sub.end <= sub.start:
            codes.append(ISSUE_END_BEFORE_START)
        if sub.duration < limits.min_duration_s and sub.end > sub.start:
            codes.append(ISSUE_TOO_SHORT)

        text_len = len(sub.text.strip())
        if sub.duration > 0 and text_len > 0 and text_len / sub.duration > limits.max_cps:
            codes.append(ISSUE_TOO_FAST)

        # Overlap col successivo
        if row + 1 < len(self._subs):
            if sub.end > self._subs[row + 1].start + 0.001:
                codes.append(ISSUE_OVERLAP)

        if not sub.text.strip():
            codes.append(ISSUE_EMPTY)
        return codes

    def _issue_message(self, code: str, sub: Subtitle) -> str:
        if code == ISSUE_END_BEFORE_START:
            return "La fine precede o coincide con l'inizio"
        if code == ISSUE_TOO_SHORT:
            return (f"Durata troppo breve ({sub.duration:.2f}s < "
                    f"{active_readability().min_duration_s:g}s)")
        if code == ISSUE_TOO_FAST:
            cps = len(sub.text.strip()) / sub.duration
            return f"Troppo veloce ({cps:.1f} CPS, max {active_readability().max_cps:g})"
        if code == ISSUE_OVERLAP:
            return "Overlap con il sottotitolo successivo"
        return "Testo vuoto"

    def row_issues(self, row: int) -> list[str]:
        """Restituisce lista di problemi per la riga (stringhe leggibili)."""
        if not (0 <= row < len(self._subs)):
            return []
        sub = self._subs[row]
        return [self._issue_message(c, sub) for c in self.row_issue_codes(row)]

    def row_severity(self, row: int) -> str:
        """'error' | 'warning' | 'ok' (basato sui codici, non sui messaggi)."""
        codes = self.row_issue_codes(row)
        if not codes:
            return "ok"
        if any(c in ERROR_ISSUE_CODES for c in codes):
            return "error"
        return "warning"

    # ---- Colori ----
    def set_color_provider(self, provider: Optional[ColorProvider]):
        """
        Imposta il provider dei colori: `provider(name) -> QColor | None`.
        Nomi usati: row_error_bg, row_warning_bg, cps_error_fg, cps_warning_fg, index_fg.
        Con None si ripristina il provider di default.
        """
        self._color_provider = provider or default_color_provider
        if self._subs:
            top = self.index(0, 0)
            bot = self.index(len(self._subs) - 1, self.columnCount() - 1)
            self.dataChanged.emit(top, bot, [Qt.BackgroundRole, Qt.ForegroundRole])

    def _brush(self, name: str) -> Optional[QBrush]:
        color = self._color_provider(name)
        return QBrush(color) if color is not None else None

    # ---- QAbstractTableModel API ----
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._subs)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(COLUMN_HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return COLUMN_HEADERS[section]
        return None

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.NoItemFlags
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        col = index.column()
        if col in (COL_START, COL_END, COL_TEXT):
            return base | Qt.ItemIsEditable
        return base

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if not (0 <= row < len(self._subs)):
            return None
        sub = self._subs[row]

        if role in (Qt.DisplayRole, Qt.EditRole):
            if col == COL_INDEX:
                return row + 1
            if col == COL_START:
                return format_timestamp(sub.start)
            if col == COL_END:
                return format_timestamp(sub.end)
            if col == COL_DUR:
                return f"{sub.duration:.2f}s"
            if col == COL_CPS:
                t = sub.text.strip()
                if sub.duration > 0 and t:
                    return f"{len(t) / sub.duration:.1f}"
                return "—"
            if col == COL_TEXT:
                return sub.text
            if col == COL_SOURCE:
                return sub.source_text

        if role == Qt.TextAlignmentRole:
            if col in (COL_INDEX, COL_START, COL_END, COL_DUR, COL_CPS):
                return int(Qt.AlignCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)

        if role == Qt.ForegroundRole:
            if col == COL_INDEX:
                return self._brush("index_fg")
            if col == COL_CPS:
                t = sub.text.strip()
                if sub.duration > 0 and t:
                    cps = len(t) / sub.duration
                    limits = active_readability()
                    if cps > limits.max_cps:
                        return self._brush("cps_error_fg")
                    if cps > limits.warn_cps:
                        return self._brush("cps_warning_fg")

        if role == Qt.BackgroundRole:
            sev = self.row_severity(row)
            if sev == "error":
                return self._brush("row_error_bg")
            if sev == "warning":
                return self._brush("row_warning_bg")

        if role == Qt.ToolTipRole:
            issues = self.row_issues(row)
            if issues:
                return "\n".join(f"• {i}" for i in issues)

        return None

    def setData(self, index: QModelIndex, value, role=Qt.EditRole) -> bool:
        """
        Editing diretto dal QTableView. Delega tutte le modifiche alla
        funzione `edit_handler` se settata (tipicamente: crea un QUndoCommand).
        Altrimenti applica la modifica direttamente.
        """
        if role != Qt.EditRole or not index.isValid():
            return False

        row = index.row()
        col = index.column()
        if not (0 <= row < len(self._subs)):
            return False

        if self._edit_handler is not None:
            # Lascia decidere al chiamante (QUndoStack)
            return self._edit_handler(row, col, value)

        return self._apply_edit(row, col, value)

    # ---- Edit handler injection ----
    def set_edit_handler(self, handler):
        """Registra una callback che riceve (row, col, value) e può creare QUndoCommand."""
        self._edit_handler = handler

    def apply_edit_raw(self, row: int, col: int, value) -> bool:
        """API pubblica per i QUndoCommand: scrive senza richiamare il handler."""
        return self._apply_edit(row, col, value)

    def _apply_edit(self, row: int, col: int, value) -> bool:
        sub = self._subs[row]

        if col == COL_TEXT:
            # strip solo ai bordi: gli a capo interni sono contenuto del sottotitolo
            new_text = str(value).replace("\r\n", "\n").strip()
            if new_text == sub.text:
                return False
            sub.text = new_text
        elif col == COL_START:
            new_val = parse_timestamp(str(value))
            if new_val is None:
                return False
            if abs(new_val - sub.start) < 0.0005:
                return False
            sub.start = max(0.0, new_val)
        elif col == COL_END:
            new_val = parse_timestamp(str(value))
            if new_val is None:
                return False
            if abs(new_val - sub.end) < 0.0005:
                return False
            sub.end = max(0.0, new_val)
        else:
            return False

        # Refresh riga + righe adiacenti (overlap)
        top = self.index(row, 0)
        bot = self.index(row, self.columnCount() - 1)
        self.dataChanged.emit(top, bot, [Qt.DisplayRole, Qt.EditRole, Qt.BackgroundRole])
        self._emit_adjacent(row)
        self.dataModified.emit()
        return True
