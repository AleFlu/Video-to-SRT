"""
work_locks.py — Lavori pesanti fra più copie dell'app aperte insieme.

La coda di ``ui.progress_widget._Activity`` vale dentro una copia dell'app. Su Windows ogni
avvio è un processo nuovo: due copie potevano caricare due modelli di traduzione su un
computer da 8 GB. Queste serrature (file in ``<app_cache_dir>/locks``) portano le stesse
regole fra copie diverse: una traduzione alla volta, mai insieme a una trascrizione; più
trascrizioni insieme sì.

  - ``translation.lock``: tenuta da chi traduce.
  - ``transcribing_<pid>.lock``: tenuta da ogni copia mentre trascrive.

Chi vuole tradurre prende ``translation.lock`` e poi guarda le trascrizioni delle altre
copie; chi vuole trascrivere prende la sua e poi guarda la traduzione. Se l'altro c'è,
lascia e riprova più tardi: così due copie che partono insieme non lavorano mai insieme.
QLockFile riconosce le serrature di un processo che non c'è più (crash) e le libera.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Callable, Optional, Tuple

from PySide6.QtCore import QLockFile

import platform_support

logger = logging.getLogger(__name__)

TRANSLATION_LOCK = "translation.lock"
_TRANSCRIBING_RE = re.compile(r"^transcribing_(\d+)\.lock$")


def default_folder() -> Path:
    return platform_support.app_cache_dir() / "locks"


def _probe(path: Path) -> QLockFile:
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)       # mai "vecchia" per il tempo: solo se il processo è morto
    return lock


def held_by_another_process(path: Path) -> bool:
    """True se un altro processo vivo tiene la serratura ``path``."""
    if not path.exists():
        return False
    probe = _probe(path)
    if probe.tryLock(0):
        probe.unlock()             # orfana (crash): ora è sparita
        return False
    return probe.error() == QLockFile.LockError.LockFailedError


class WorkLocks:
    """Le serrature di questa copia dell'app. ``folder()`` si legge a ogni uso."""

    def __init__(self, folder: Optional[Callable[[], Path]] = None):
        self._folder = folder or (lambda: default_folder())
        self._translation: Optional[QLockFile] = None
        self._transcribing: Optional[QLockFile] = None
        self._translating = False
        self._transcribing_on = False

    def _take(self, name: str) -> Tuple[bool, Optional[QLockFile]]:
        """(presa, serratura). Una cartella non scrivibile non blocca il lavoro: presa,
        senza file."""
        folder = self._folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning("Cartella delle serrature non disponibile (%s): %s", folder, e)
            return True, None
        lock = _probe(folder / name)
        if lock.tryLock(0):
            return True, lock
        if lock.error() == QLockFile.LockError.LockFailedError:
            return False, None
        logger.warning("Serratura %s non utilizzabile (errore %s): si lavora senza",
                       name, lock.error())
        return True, None

    def _others_transcribing(self) -> bool:
        try:
            files = list(self._folder().glob("transcribing_*.lock"))
        except OSError:
            return False
        for path in files:
            m = _TRANSCRIBING_RE.match(path.name)
            if m and int(m.group(1)) != os.getpid() and held_by_another_process(path):
                return True
        return False

    def _another_translating(self) -> bool:
        return held_by_another_process(self._folder() / TRANSLATION_LOCK)

    def start_translation(self) -> bool:
        """Prende il posto della traduzione; False se un'altra copia traduce o trascrive."""
        if self._translating:
            return True
        ok, lock = self._take(TRANSLATION_LOCK)
        if not ok:
            return False
        if self._others_transcribing():
            if lock is not None:
                lock.unlock()
            return False
        self._translation, self._translating = lock, True
        return True

    def end_translation(self) -> None:
        if self._translation is not None:
            self._translation.unlock()
        self._translation, self._translating = None, False

    def start_transcription(self) -> bool:
        """Segna che questa copia trascrive; False se un'altra copia traduce."""
        if self._transcribing_on:
            return True
        ok, lock = self._take(f"transcribing_{os.getpid()}.lock")
        if not ok:
            return False
        if not self._translating and self._another_translating():
            if lock is not None:
                lock.unlock()
            return False
        self._transcribing, self._transcribing_on = lock, True
        return True

    def end_transcription(self) -> None:
        if self._transcribing is not None:
            self._transcribing.unlock()
        self._transcribing, self._transcribing_on = None, False
