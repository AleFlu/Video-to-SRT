"""
test_translation_worker.py — Il worker della traduzione con un traduttore finto: segnali
di fine, errore e annullamento; il traduttore si chiude sempre.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.subtitle_model import Subtitle  # noqa: E402
from core.translation_worker import TranslationWorker  # noqa: E402
from core.translator import FakeTranslator  # noqa: E402


def echo(prompt):            # traduttore finto: "it:" davanti a ogni riga numerata
    out = []
    for line in prompt.split("Subtitles:\n", 1)[1].splitlines():
        n, rest = line.split(". ", 1)
        out.append(f"{n}. it:{rest.split('] ', 1)[1]}")
    return "\n".join(out)


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _worker(tmp_path, factory):
    w = TranslationWorker([Subtitle(0, 1, "Hi.")], model_path=tmp_path / "x.gguf",
                          subtitle_format="film", source_lang="en", target_lang="it",
                          glossary=(), cache_dir=tmp_path, translator_factory=factory)
    got = {"finished": [], "failed": [], "cancelled": [], "progress": [], "text": []}
    w.finished.connect(got["finished"].append)
    w.failed.connect(got["failed"].append)
    w.cancelled.connect(lambda: got["cancelled"].append(True))
    w.progress.connect(got["progress"].append)
    w.text.connect(got["text"].append)
    return w, got


def test_worker_emits_finished_and_closes_translator(tmp_path):
    closed = []

    class F(FakeTranslator):
        def close(self):
            closed.append(True)

    w, got = _worker(tmp_path, lambda p: F(echo))
    w.run()
    assert got["finished"][0][0].text == "it:Hi." and closed == [True]
    assert got["progress"][-1] == pytest.approx(1.0) and got["text"] == ["it:Hi."]
    assert (tmp_path / "x__it.json").is_file()


def test_worker_reports_unreadable_model(tmp_path):
    def broken(path):
        raise ValueError("bad magic")

    w, got = _worker(tmp_path, broken)
    w.run()
    assert got["failed"] == ["Modello di traduzione non leggibile: bad magic"]


def test_worker_failure_closes_translator(tmp_path):
    closed = []

    class F(FakeTranslator):
        def close(self):
            closed.append(True)

    def boom(p):
        raise RuntimeError("memoria finita")

    w, got = _worker(tmp_path, lambda p: F(boom))
    w.run()
    assert got["failed"] == ["memoria finita"] and closed == [True]


def test_worker_cancel(tmp_path):
    w, got = _worker(tmp_path, lambda p: FakeTranslator(echo))
    w.request_cancel()
    w.run()
    assert got["cancelled"] == [True] and got["finished"] == []
