"""
translation_worker.py — Worker per tradurre i sottotitoli in un QThread separato.

Carica il modello, traduce (``core.translate_project``) e lo libera sempre alla fine,
anche dopo un errore o un annullamento: su un Mac da 8 GB il modello di traduzione e
Whisper non stanno in memoria insieme. La cache si pulisce qui, una volta per traduzione.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from PySide6.QtCore import QObject, Signal

from core.subtitle_model import Subtitle
from core.translate_project import TranslationCancelled, translate_subtitles
from core.translation_cache import TranslationCache
from core.translator import LlamaTranslator, Translator

log = logging.getLogger(__name__)


class TranslationWorker(QObject):
    """
    Eseguibile in un QThread separato.
    Segnali:
      - status(str)     : messaggio da mostrare in UI
      - progress(float) : 0.0 .. 1.0
      - text(str)       : riga appena tradotta
      - finished(list)  : sottotitoli tradotti (Subtitle)
      - failed(str)     : errore
      - cancelled()     : annullato dall'utente
    """

    status = Signal(str)
    progress = Signal(float)
    text = Signal(str)
    finished = Signal(list)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, subs: Sequence[Subtitle], *, model_path: Path, subtitle_format: str,
                 source_lang: str, target_lang: str, glossary: Sequence[str] = (),
                 cache_dir: Path,
                 translator_factory: Callable[[Path], Translator] = LlamaTranslator):
        super().__init__()
        self._subs: List[Subtitle] = list(subs)
        self._model_path = Path(model_path)
        self._format = subtitle_format
        self._source_lang = source_lang
        self._target_lang = target_lang
        self._glossary = tuple(glossary)
        self._cache_dir = Path(cache_dir)
        self._factory = translator_factory
        self._cancel = threading.Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        cache = TranslationCache(self._cache_dir, self._model_path.stem, self._target_lang)
        cache.prune()
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        self.status.emit("Caricamento del modello di traduzione…")
        translator: Optional[Translator] = None
        try:
            translator = self._factory(self._model_path)
        except Exception as e:  # noqa: BLE001 — file rotto, formato sconosciuto, memoria
            log.exception("Modello di traduzione non caricato")
            self.failed.emit(f"Modello di traduzione non leggibile: {e}")
            return
        try:
            self.status.emit("Traduzione in corso…")
            out = translate_subtitles(
                self._subs, translator, subtitle_format=self._format,
                source_lang=self._source_lang, target_lang=self._target_lang, cache=cache,
                glossary=self._glossary,
                on_progress=lambda d, t: self.progress.emit(d / t if t else 1.0),
                on_text=self.text.emit, cancel_event=self._cancel)
        except TranslationCancelled:
            self.cancelled.emit()
        except Exception as e:  # noqa: BLE001 — riportato alla UI
            log.exception("Traduzione non riuscita")
            self.failed.emit(str(e))
        else:
            self.finished.emit(out)
        finally:
            translator.close()
