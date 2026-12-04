"""
test_work_locks.py — Le regole dei lavori pesanti fra due copie dell'app: l'altra copia è
un processo vero che tiene la sua serratura.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

from core.work_locks import TRANSLATION_LOCK, WorkLocks, held_by_another_process

_HOLD = (
    "import sys\n"
    "from PySide6.QtCore import QLockFile\n"
    "lock = QLockFile(sys.argv[1])\n"
    "lock.setStaleLockTime(0)\n"
    "print('preso' if lock.tryLock(0) else 'occupato', flush=True)\n"
    "sys.stdin.read()\n"
)


@contextlib.contextmanager
def other_copy_holding(path: Path):
    """Un'altra copia dell'app (processo vero) che tiene ``path`` finché il blocco dura."""
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([sys.executable, "-c", _HOLD, str(path)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "preso"
        yield proc
    finally:
        proc.stdin.close()
        proc.wait(10)


def _locks(tmp_path) -> WorkLocks:
    return WorkLocks(lambda: tmp_path)


def test_only_one_copy_translates(tmp_path):
    mine = _locks(tmp_path)
    with other_copy_holding(tmp_path / TRANSLATION_LOCK):
        assert not mine.start_translation()
    assert mine.start_translation()
    mine.end_translation()


def test_translation_waits_for_a_transcription_in_another_copy(tmp_path):
    mine = _locks(tmp_path)
    with other_copy_holding(tmp_path / "transcribing_999999.lock"):
        assert not mine.start_translation()
        assert not (tmp_path / TRANSLATION_LOCK).exists()      # lasciata, non tenuta
    assert mine.start_translation()
    mine.end_translation()


def test_transcription_waits_while_another_copy_translates(tmp_path):
    mine = _locks(tmp_path)
    with other_copy_holding(tmp_path / TRANSLATION_LOCK):
        assert not mine.start_transcription()
        assert not (tmp_path / f"transcribing_{os.getpid()}.lock").exists()
    assert mine.start_transcription()
    mine.end_transcription()


def test_transcriptions_of_two_copies_run_together(tmp_path):
    mine = _locks(tmp_path)
    with other_copy_holding(tmp_path / "transcribing_999999.lock"):
        assert mine.start_transcription()
        mine.end_transcription()


def test_my_own_locks_do_not_block_me_and_are_released(tmp_path):
    mine = _locks(tmp_path)
    assert mine.start_transcription() and mine.start_transcription()   # più trascrizioni
    mine.end_transcription()
    assert mine.start_translation()
    assert not held_by_another_process(tmp_path / f"transcribing_{os.getpid()}.lock")
    mine.end_translation()
    other = _locks(tmp_path)                    # serratura lasciata: un'altra la prende
    assert other.start_translation()
    other.end_translation()


def test_a_crashed_copy_does_not_block_forever(tmp_path):
    path = tmp_path / TRANSLATION_LOCK
    with other_copy_holding(path) as proc:
        proc.kill()                              # crash: il file resta, il processo no
        proc.wait(10)
        assert path.exists()
        assert _locks(tmp_path).start_translation()


def test_an_unwritable_folder_does_not_stop_the_work(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    mine = WorkLocks(lambda: blocker / "locks")  # la "cartella" è un file: niente serrature
    assert mine.start_translation() and mine.start_transcription()
    mine.end_translation()
    mine.end_transcription()
