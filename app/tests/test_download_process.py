"""
test_download_process.py — I download dei modelli girano in un processo a parte, così
"Annulla" li ferma davvero (un thread non si può fermare: il download continuava in
sottofondo). E il modello di traduzione è quello esatto: versione fissata e impronta
SHA-256 controllata.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import translation_models as tm
from core import whisper_models as wm


# Funzioni a livello di modulo: il processo figlio le ritrova importando questo file

def _beat_forever(path: str) -> None:
    """Scrive pid e un contatore ogni 50 ms, finché qualcuno non ferma il processo."""
    n = 0
    while True:
        n += 1
        Path(path).write_text(f"{os.getpid()} {n}", encoding="utf-8")
        time.sleep(0.05)


def _fail(message: str) -> None:
    raise OSError(message)


def _write(path: str) -> None:
    Path(path).write_text("fatto", encoding="utf-8")


def test_cancel_stops_the_download_process(tmp_path):
    beat = tmp_path / "beat"
    cancel = threading.Event()

    def on_tick():
        if beat.exists():
            cancel.set()

    started = time.monotonic()
    with pytest.raises(wm.DownloadCancelled):
        wm.run_fetch(_beat_forever, (str(beat),), label="prova",
                     cancel_event=cancel, poll_s=0.05, on_tick=on_tick)
    assert time.monotonic() - started < 30
    pid = int(beat.read_text(encoding="utf-8").split()[0])
    assert pid != os.getpid()                        # era davvero un altro processo
    # (senza os.kill: su Windows non controlla un processo, lo termina)
    last = beat.read_text(encoding="utf-8")
    time.sleep(0.5)
    assert beat.read_text(encoding="utf-8") == last  # fermo: non scarica più


def test_error_in_the_process_comes_back_as_text(tmp_path):
    error = wm.run_fetch(_fail, ("connection refused",), label="prova", poll_s=0.05)
    assert "connection refused" in error


def test_finished_process_returns_no_error(tmp_path):
    out = tmp_path / "x"
    assert wm.run_fetch(_write, (str(out),), label="prova", poll_s=0.05) is None
    assert out.read_text(encoding="utf-8") == "fatto"


def test_a_function_defined_at_runtime_runs_in_a_thread(tmp_path):
    # quelle sostituite nei test non si possono passare a un altro processo
    seen = []
    assert wm.run_fetch(lambda x: seen.append(x), ("a",), label="prova", poll_s=0.01) is None
    assert seen == ["a"]


# ── Modello di traduzione: versione fissata e impronta ───────────────────────

def _fake_hub(monkeypatch, tmp_path, content: bytes):
    """huggingface_hub finto (in CI non è installato: arriva con faster-whisper)."""
    import types
    calls = []

    def fake_download(repo_id, filename, revision=None, **kw):
        calls.append({"repo_id": repo_id, "filename": filename, "revision": revision})
        snap = tmp_path / "snap"
        snap.mkdir(exist_ok=True)
        path = snap / filename
        path.write_bytes(content)
        return str(path)

    monkeypatch.setitem(sys.modules, "huggingface_hub",
                        types.SimpleNamespace(hf_hub_download=fake_download))
    return calls


def test_translation_model_is_pinned_and_checked(monkeypatch, tmp_path):
    content = b"gguf finto"
    monkeypatch.setitem(tm.MODEL, "sha256", hashlib.sha256(content).hexdigest())
    calls = _fake_hub(monkeypatch, tmp_path, content)
    tm._fetch()
    assert calls == [{"repo_id": tm.MODEL["repo"], "filename": tm.MODEL["file"],
                      "revision": tm.MODEL["revision"]}]


def test_translation_model_with_another_fingerprint_is_refused_and_removed(monkeypatch,
                                                                          tmp_path):
    monkeypatch.setitem(tm.MODEL, "sha256", "0" * 64)
    _fake_hub(monkeypatch, tmp_path, b"file diverso")
    with pytest.raises(RuntimeError, match="non corrisponde"):
        tm._fetch()
    assert not (tmp_path / "snap" / str(tm.MODEL["file"])).exists()


def test_pinned_model_constants_match_the_real_file():
    assert len(str(tm.MODEL["revision"])) == 40 and len(str(tm.MODEL["sha256"])) == 64
    assert tm.MODEL["bytes"] == 4_590_807_392


def test_only_the_pinned_revision_counts_as_downloaded(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    snaps = tmp_path / ("models--" + str(tm.MODEL["repo"]).replace("/", "--")) / "snapshots"
    other = snaps / ("1" * 40)
    other.mkdir(parents=True)
    (other / str(tm.MODEL["file"])).write_bytes(b"x")
    assert tm.cached_path() is None                  # un'altra versione: va riscaricato
    pinned = snaps / str(tm.MODEL["revision"])
    pinned.mkdir()
    (pinned / str(tm.MODEL["file"])).write_bytes(b"x")
    assert tm.cached_path() == pinned / str(tm.MODEL["file"])
