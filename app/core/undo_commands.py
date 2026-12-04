"""
undo_commands.py — QUndoCommand per operazioni sull'editor.

Ogni comando conosce il model e ha undo()/redo() simmetrici.
Il `command_id` abilita il merge di comandi consecutivi dello stesso tipo
(es: typing nel testo → un solo undo).
"""

from __future__ import annotations
import bisect
from dataclasses import replace
from typing import Callable

from PySide6.QtGui import QUndoCommand

from core.subtitle_layout import dialogue_text, is_dialogue
from core.subtitle_model import Subtitle
from core.word_timing import word_spans
from core.subtitle_table_model import (
    SubtitleTableModel, COL_START, COL_END, COL_TEXT
)


# Tutti i merge ID devono essere positivi e distinti per tipo di operazione
CMD_EDIT_TEXT  = 1001
CMD_EDIT_START = 1002
CMD_EDIT_END   = 1003


class EditFieldCommand(QUndoCommand):
    """Modifica singola cella (testo/start/end) con merge di edit consecutivi."""

    def __init__(self, model: SubtitleTableModel, row: int, col: int,
                 old_value, new_value, description: str):
        super().__init__(description)
        self.model = model
        self.row = row
        self.col = col
        self.old_value = old_value
        self.new_value = new_value

    def id(self) -> int:
        if self.col == COL_TEXT:
            return CMD_EDIT_TEXT
        if self.col == COL_START:
            return CMD_EDIT_START
        if self.col == COL_END:
            return CMD_EDIT_END
        return -1

    def mergeWith(self, other: QUndoCommand) -> bool:
        # Si uniscono solo edit di testo (typing continuo): ogni modifica di
        # start/end deve restare un passo di undo separato.
        if not isinstance(other, EditFieldCommand):
            return False
        if self.col != COL_TEXT or other.col != COL_TEXT:
            return False
        if other.row != self.row or other.col != self.col:
            return False
        # Assorbi il nuovo valore mantenendo l'old originale
        self.new_value = other.new_value
        return True

    def redo(self):
        self.model.apply_edit_raw(self.row, self.col, self.new_value)

    def undo(self):
        self.model.apply_edit_raw(self.row, self.col, self.old_value)


class DeleteSubtitleCommand(QUndoCommand):
    """Elimina una o più righe (selezione multipla)."""

    def __init__(self, model: SubtitleTableModel, rows: list[int]):
        super().__init__(f"Elimina {len(rows)} sottotitolo/i")
        self.model = model
        # Conserva riga + oggetto (copia) per poterli ripristinare
        rows_sorted = sorted(set(rows))
        self._backup = [(r, replace(model.subtitle_at(r))) for r in rows_sorted
                        if model.subtitle_at(r) is not None]

    def redo(self):
        # Rimuovi dall'alto verso il basso: rimuovi prima gli indici più alti
        for r, _sub in sorted(self._backup, key=lambda x: -x[0]):
            self.model.remove_subtitle(r)

    def undo(self):
        # Reinserisci dal basso verso l'alto
        for r, sub in sorted(self._backup, key=lambda x: x[0]):
            self.model.insert_subtitle(r, replace(sub))


class SplitSubtitleCommand(QUndoCommand):
    """
    Divide un sottotitolo in due a una posizione del testo (split_pos).
    Il tempo viene diviso proporzionalmente alla lunghezza del testo.
    """

    def __init__(self, model: SubtitleTableModel, row: int, split_pos: int):
        super().__init__("Dividi sottotitolo")
        self.model = model
        self.row = row
        self.split_pos = split_pos
        sub = model.subtitle_at(row)
        self._original = replace(sub) if sub else None

    def redo(self):
        orig = self._original
        if orig is None:
            return
        if len(orig.speakers) == 2 and is_dialogue(orig.text):
            self._split_dialogue(orig)
            return
        text = orig.text
        pos = max(1, min(len(text) - 1, self.split_pos))

        # Aggiusta pos al confine di parola più vicino per non spezzare una parola.
        # Cerca uno spazio a sinistra e uno a destra, prende quello più vicino.
        left_space  = text.rfind(" ", 0, pos)    # ultimo spazio prima di pos
        right_space = text.find(" ", pos)         # primo spazio dopo pos

        if left_space == -1 and right_space == -1:
            # Nessuno spazio nel testo → non si può dividere
            return

        if left_space == -1:
            pos = right_space
        elif right_space == -1:
            pos = left_space
        else:
            # Prende il confine più vicino a pos originale
            if (pos - left_space) <= (right_space - pos):
                pos = left_space
            else:
                pos = right_space

        # pos è ora sull'indice dello spazio: left finisce qui, right inizia dopo
        left_text  = text[:pos].rstrip()
        right_text = text[pos:].lstrip()

        if not left_text or not right_text:
            # Split non produce 2 testi validi → no-op
            return

        # Tempo: inizio della prima parola della seconda metà se si conoscono i tempi
        # delle parole, altrimenti in proporzione alla lunghezza del testo
        spans = word_spans(orig) if orig.words else []
        k = len(left_text.split())
        if 0 < k < len(spans) and orig.start < spans[k][0] < orig.end:
            mid_time = spans[k][0]
        else:
            total = len(text.strip()) or 1
            ratio = len(left_text) / total
            duration = orig.end - orig.start
            mid_time = orig.start + duration * ratio

        # Testo non ancora modificato: ogni metà resta "di Whisper" (parole incerte
        # evidenziate); altrimenti entrambe tengono la trascrizione intera (ortografia).
        fresh = orig.unedited
        left = Subtitle(start=orig.start, end=mid_time, text=left_text,
                        confidence=orig.confidence,
                        asr_text=left_text if fresh else orig.asr_text,
                        uncertain=orig.uncertain, words=tuple(spans[:k]),
                        speakers=orig.speakers)
        right = Subtitle(start=mid_time, end=orig.end, text=right_text,
                         confidence=orig.confidence,
                         asr_text=right_text if fresh else orig.asr_text,
                         uncertain=orig.uncertain, words=tuple(spans[k:]),
                         speakers=orig.speakers)
        # Tradotto: l'originale non si sa dividere, resta intero sulla prima metà
        left = replace(left, source_text=orig.source_text, source_words=orig.source_words,
                       source_uncertain=orig.source_uncertain)

        self.model.replace_subtitle(self.row, left)
        self.model.insert_subtitle(self.row + 1, right)

    def _split_dialogue(self, orig: Subtitle) -> None:
        """Un dialogo si divide sempre tra le due battute: ognuna torna un sottotitolo
        della sua voce, senza trattino; il tempo si divide in proporzione al testo."""
        lines = [ln.strip().lstrip("-–").strip() for ln in orig.text.split("\n") if ln.strip()]
        first, second = lines[0], " ".join(lines[1:])
        mid = orig.start + (orig.end - orig.start) * len(first) / max(1, len(first) + len(second))
        fresh = orig.unedited
        self.model.replace_subtitle(self.row, replace(
            orig, end=mid, text=first, asr_text=first if fresh else orig.asr_text,
            speakers=orig.speakers[:1], words=tuple(w for w in orig.words if w[0] < mid)))
        self.model.insert_subtitle(self.row + 1, replace(
            orig, start=mid, text=second, asr_text=second if fresh else orig.asr_text,
            speakers=orig.speakers[1:], words=tuple(w for w in orig.words if w[0] >= mid),
            source_text="", source_words=(), source_uncertain=()))

    def undo(self):
        if self._original is None:
            return
        # Rimuovi la riga inserita e ripristina l'originale
        self.model.remove_subtitle(self.row + 1)
        self.model.replace_subtitle(self.row, replace(self._original))


class MergeWithNextCommand(QUndoCommand):
    """Unisce la riga `row` con la riga `row+1` in un unico sottotitolo."""

    def __init__(self, model: SubtitleTableModel, row: int):
        super().__init__("Unisci con successivo")
        self.model = model
        self.row = row
        cur = model.subtitle_at(row)
        nxt = model.subtitle_at(row + 1)
        self._current = replace(cur) if cur else None
        self._next = replace(nxt) if nxt else None

    def redo(self):
        if self._current is None or self._next is None:
            return
        cur, nxt = self._current, self._next
        speakers = cur.speakers or nxt.speakers
        merged_text = (cur.text + " " + nxt.text).strip()
        if (len(cur.speakers) == 1 and len(nxt.speakers) == 1
                and cur.speakers != nxt.speakers):
            # due voci diverse: il risultato è un dialogo, una voce per riga
            merged_text = dialogue_text([cur.text, nxt.text])
            speakers = cur.speakers + nxt.speakers
        merged = Subtitle(
            start=self._current.start,
            end=self._next.end,
            text=merged_text,
            confidence=min(self._current.confidence, self._next.confidence),
            asr_text=" ".join(t for t in (self._current.asr_text, self._next.asr_text) if t),
            uncertain=self._current.uncertain + tuple(
                w for w in self._next.uncertain if w not in self._current.uncertain),
            words=_merged_words(self._current, self._next),
            speakers=speakers,
            source_text=" ".join(t for t in (cur.source_text, nxt.source_text) if t),
            source_words=_merged_source_words(cur, nxt),
            source_uncertain=cur.source_uncertain + tuple(
                w for w in nxt.source_uncertain if w not in cur.source_uncertain),
        )
        self.model.remove_subtitle(self.row + 1)
        self.model.replace_subtitle(self.row, merged)

    def undo(self):
        if self._current is None or self._next is None:
            return
        self.model.replace_subtitle(self.row, replace(self._current))
        self.model.insert_subtitle(self.row + 1, replace(self._next))


def _merged_words(first: Subtitle, second: Subtitle) -> tuple:
    """Parole di due sottotitoli uniti (vuoto se nessuno dei due le ha)."""
    if not first.words and not second.words:
        return ()
    return tuple(word_spans(first)) + tuple(word_spans(second))


def _merged_source_words(first: Subtitle, second: Subtitle) -> tuple:
    """Parole originali di due sottotitoli tradotti uniti, così come sono: non si
    riallineano al testo, che è la traduzione."""
    return tuple(first.source_words) + tuple(second.source_words)


def shifted_words(words: tuple, delta: float) -> tuple:
    """Parole spostate di ``delta`` secondi (il sottotitolo si sposta tutto insieme)."""
    return tuple((round(a + delta, 3), round(b + delta, 3), t) for a, b, t in words)


class ShiftWordsCommand(QUndoCommand):
    """Sposta di ``delta`` secondi le parole di un sottotitolo spostato tutto insieme
    (inizio e fine cambiati della stessa quantità): restano sulle stesse sillabe."""

    def __init__(self, model: SubtitleTableModel, row: int, delta: float):
        super().__init__("Sposta parole")
        self.model = model
        self.row = row
        self.delta = delta

    def _apply(self, delta: float):
        sub = self.model.subtitle_at(self.row)
        if sub is not None and (sub.words or sub.source_words):
            self.model.replace_subtitle(self.row, replace(
                sub, words=shifted_words(sub.words, delta),
                source_words=shifted_words(sub.source_words, delta)))

    def redo(self):
        self._apply(self.delta)

    def undo(self):
        self._apply(-self.delta)


class ReplaceAllCommand(QUndoCommand):
    """Find & Replace su tutti i sottotitoli. Atomico: un solo undo."""

    def __init__(self, model: SubtitleTableModel,
                 replacements: list[tuple[int, str, str]]):
        """
        replacements: lista di (row, old_text, new_text) — già calcolata.
        """
        super().__init__(f"Sostituisci {len(replacements)} occorrenze")
        self.model = model
        self.replacements = replacements

    def redo(self):
        for row, _old, new in self.replacements:
            self.model.apply_edit_raw(row, COL_TEXT, new)

    def undo(self):
        for row, old, _new in self.replacements:
            self.model.apply_edit_raw(row, COL_TEXT, old)


def _sorted_row(model: SubtitleTableModel, start: float) -> int:
    """Posizione in cui va un sottotitolo che comincia a ``start`` (righe in ordine)."""
    subs = model.subtitles()
    return bisect.bisect_right([s.start for s in subs], start)


class SwapTextsCommand(QUndoCommand):
    """Scambia il testo (con i dati di revisione) di due sottotitoli; i tempi restano."""

    def __init__(self, model: SubtitleTableModel, row_a: int, row_b: int):
        super().__init__("Scambia sottotitoli")
        self.model = model
        self.rows = (row_a, row_b)

    def _swap(self):
        a, b = self.rows
        sa, sb = self.model.subtitle_at(a), self.model.subtitle_at(b)
        if sa is None or sb is None:
            return
        self.model.replace_subtitle(a, replace(sb, start=sa.start, end=sa.end))
        self.model.replace_subtitle(b, replace(sa, start=sb.start, end=sb.end))

    def redo(self):
        self._swap()

    def undo(self):
        self._swap()


class MoveSubtitleCommand(QUndoCommand):
    """Sposta un sottotitolo a nuovi tempi anche oltre i vicini: la riga va al suo posto
    nell'ordine (``new_row`` dopo ``redo``)."""

    def __init__(self, model: SubtitleTableModel, row: int, start: float, end: float):
        super().__init__("Sposta sottotitolo")
        self.model = model
        self.row = row
        self._old = replace(model.subtitle_at(row))
        self._times = (start, end)
        self.new_row = row

    def redo(self):
        self.model.remove_subtitle(self.row)
        start, end = self._times
        self.new_row = _sorted_row(self.model, start)
        self.model.insert_subtitle(self.new_row, replace(
            self._old, start=start, end=end,
            words=shifted_words(self._old.words, start - self._old.start),
            source_words=shifted_words(self._old.source_words, start - self._old.start)))

    def undo(self):
        self.model.remove_subtitle(self.new_row)
        self.model.insert_subtitle(self.row, replace(self._old))


class InsertSubtitleCommand(QUndoCommand):
    """Aggiunge un sottotitolo al suo posto nell'ordine (``row`` dopo ``redo``)."""

    def __init__(self, model: SubtitleTableModel, sub: Subtitle):
        super().__init__("Nuovo sottotitolo")
        self.model = model
        self._sub = replace(sub)
        self.row = -1

    def redo(self):
        self.row = _sorted_row(self.model, self._sub.start)
        self.model.insert_subtitle(self.row, replace(self._sub))

    def undo(self):
        self.model.remove_subtitle(self.row)


class ReplaceSubtitlesCommand(QUndoCommand):
    """Tutti i sottotitoli sostituiti in un colpo (traduzione dall'editor): un solo passo
    di annullamento, con la lista intera prima e dopo."""

    def __init__(self, model: SubtitleTableModel, new_subs: list,
                 text: str = "Traduci in italiano"):
        super().__init__(text)
        self.model = model
        self.old = [replace(s) for s in model.subtitles()]
        self.new = [replace(s) for s in new_subs]

    def redo(self):
        self.model.set_subtitles([replace(s) for s in self.new])

    def undo(self):
        self.model.set_subtitles([replace(s) for s in self.old])


class SetSpeakersCommand(QUndoCommand):
    """Cambia chi parla in un sottotitolo (una voce, o due per un dialogo)."""

    def __init__(self, model: SubtitleTableModel, row: int, speakers: tuple):
        super().__init__("Cambia chi parla")
        self.model = model
        self.row = row
        self._old = tuple(model.subtitle_at(row).speakers)
        self._new = tuple(speakers)

    def redo(self):
        sub = self.model.subtitle_at(self.row)
        if sub is not None:
            self.model.replace_subtitle(self.row, replace(sub, speakers=self._new))

    def undo(self):
        sub = self.model.subtitle_at(self.row)
        if sub is not None:
            self.model.replace_subtitle(self.row, replace(sub, speakers=self._old))


class RenameSpeakerCommand(QUndoCommand):
    """Dà un nome a una voce ("" = torna "Persona N")."""

    def __init__(self, model: SubtitleTableModel, code: str, name: str):
        super().__init__("Rinomina persona")
        self.model = model
        self._old = model.speaker_names()
        self._new = dict(self._old)
        name = " ".join(str(name).split())
        if name:
            self._new[code] = name
        else:
            self._new.pop(code, None)

    def redo(self):
        self.model.set_speaker_names(self._new)

    def undo(self):
        self.model.set_speaker_names(self._old)


class CaptionStyleCommand(QUndoCommand):
    """Stile dei sottotitoli sul video (dato del progetto, non di un sottotitolo): passa
    dalla pila di annullamento perché conti come modifica non salvata. Più scelte di fila
    sono un solo passo."""

    _ID = 0x5717

    def __init__(self, apply: Callable[[str], None], old: str, new: str):
        super().__init__("Stile dei sottotitoli")
        self._apply = apply
        self._old = old
        self._new = new

    def id(self) -> int:  # noqa: A003 (API Qt)
        return self._ID

    def mergeWith(self, other: QUndoCommand) -> bool:  # noqa: N802 (API Qt)
        if not isinstance(other, CaptionStyleCommand):
            return False
        self._new = other._new
        self.setObsolete(self._new == self._old)    # tornati allo stile di prima
        return True

    def redo(self):
        self._apply(self._new)

    def undo(self):
        self._apply(self._old)
