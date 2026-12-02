"""
test_traduzione_prova.py — Misure della prova dei modelli di traduzione
(``tools/traduzione_prova.py``): chrF, rispezzatura per il Dinamico, clip senza riferimento.
Niente llama.cpp né modelli.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from traduzione_prova import chrf, gemma_turn, score_clip, split_by_words  # noqa: E402


def test_chrf_bounds():
    assert chrf(["ciao a tutti"], ["ciao a tutti"]) == pytest.approx(100.0)
    assert chrf(["zzz"], ["ciao"]) == pytest.approx(0.0)
    assert 0 < chrf(["ciao a tutti"], ["ciao a voi"]) < 100


def test_chrf_ignores_spaces():
    assert chrf(["ciaoatutti"], ["ciao a tutti"]) == pytest.approx(100.0)


def test_split_by_words_covers_the_span_in_order():
    parts = split_by_words("uno due tre quattro cinque", 10.0, 15.0, 3)
    assert [p[2] for p in parts] == ["uno due tre", "quattro cinque"]
    assert parts[0][0] == 10.0 and parts[-1][1] == 15.0 and parts[0][1] <= parts[1][0]


def test_clip_without_reference_has_no_chrf(tmp_path):
    entry = score_clip(["Ciao."], tmp_path / "riferimenti_it" / "x.txt")
    assert "chrf" not in entry and entry["lines"] == ["Ciao."]


def test_clip_with_reference_has_chrf(tmp_path):
    ref = tmp_path / "x.txt"
    ref.write_text("Ciao.\nA presto.\n", encoding="utf-8")
    assert score_clip(["Ciao.", "A presto."], ref)["chrf"] == pytest.approx(100.0)


def test_gemma_turn_format():
    assert gemma_turn("ciao") == \
        "<start_of_turn>user\nciao<end_of_turn>\n<start_of_turn>model\n"


def test_gemma4_turn_format_from_file_name():
    from pathlib import Path

    import traduzione_prova as tp
    assert tp.turn_for(Path("gemma-4-E4B-it-Q4_0.gguf"))("ciao") == \
        "<|turn>user\nciao<turn|>\n<|turn>model\n"
    assert tp.turn_for(Path("gemma-3-4b-it-Q4_K_M.gguf")) is gemma_turn


def test_run_with_fake_model_writes_dynamic_srt(tmp_path, monkeypatch):
    """Giro completo con trascrizione in cache e modello finto: niente Whisper né llama."""
    import json

    import traduzione_prova as tp

    (tmp_path / "scena.wav").write_bytes(b"")
    cache = tmp_path / "trascrizioni"
    cache.mkdir()
    (cache / "scena.reel.json").write_text(json.dumps(
        [{"start": 0.0, "end": 2.0, "text": "Hello there my friend"}]), encoding="utf-8")
    monkeypatch.setattr(tp, "load_model",
                        lambda path: lambda prompt: "1. Ciao amico mio caro")
    result = tp.run(tmp_path, tmp_path / "finto.gguf", 25, "reel", True, "en", True)
    assert result["cues"] == 1 and "chrf" not in result
    assert result["whisper_in_process"] is False
    srt = (tmp_path / "tradotti_finto" / "scena.dinamico.srt").read_text(encoding="utf-8")
    assert "Ciao amico mio" in srt and "caro" in srt
