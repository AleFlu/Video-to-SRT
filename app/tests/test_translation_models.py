"""
test_translation_models.py — Il modello di traduzione su disco: file .gguf scelto a mano o
nella cache di Hugging Face, spazio libero, llama.cpp assente. Niente download veri.
"""

from __future__ import annotations

import sys

import core.translation_models as tm
from core.translation_models import (
    MODEL, cached_path, enough_space, llama_unavailable_reason, resolve_model,
)


def test_model_catalog_is_gemma4_e4b():
    assert MODEL["repo"] == "ggml-org/gemma-4-E4B-it-GGUF"
    assert MODEL["file"] == "gemma-4-E4B-it-Q4_0.gguf"
    assert MODEL["bytes"] == 4_590_807_392                   # dimensione esatta del file


def test_resolve_prefers_existing_custom_gguf(tmp_path, monkeypatch):
    f = tmp_path / "mio.gguf"
    f.write_bytes(b"x")
    assert resolve_model(str(f)) == f
    monkeypatch.setattr(tm, "cached_path", lambda: None)
    assert resolve_model(str(tmp_path / "manca.gguf")) is None
    assert resolve_model(str(tmp_path)) is None              # cartella, non file


def test_resolve_falls_back_to_cache(tmp_path, monkeypatch):
    cached = tmp_path / "gemma.gguf"
    monkeypatch.setattr(tm, "cached_path", lambda: cached)
    assert resolve_model("") == cached


def test_cached_path_reads_hub_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    assert cached_path() is None
    snap = tmp_path / "models--ggml-org--gemma-4-E4B-it-GGUF" / "snapshots" / MODEL["revision"]
    snap.mkdir(parents=True)
    (snap / "gemma-4-E4B-it-Q4_0.gguf").write_bytes(b"x")
    assert cached_path() == snap / "gemma-4-E4B-it-Q4_0.gguf"


def test_enough_space_uses_ten_percent_margin(monkeypatch, tmp_path):
    monkeypatch.setattr(tm, "free_bytes", lambda p: int(4_590_000_000 * 1.05))
    assert not enough_space(tmp_path)
    monkeypatch.setattr(tm, "free_bytes", lambda p: int(4_590_000_000 * 1.2))
    assert enough_space(tmp_path)


def test_unavailable_reason_without_llama(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    assert llama_unavailable_reason() == "llama-cpp-python non installato"


def test_unavailable_reason_finds_package_without_importing(monkeypatch):
    monkeypatch.delitem(sys.modules, "llama_cpp", raising=False)
    monkeypatch.setattr(tm.importlib.util, "find_spec", lambda name: object())
    assert llama_unavailable_reason() == ""
    assert "llama_cpp" not in sys.modules
    monkeypatch.setattr(tm.importlib.util, "find_spec", lambda name: None)
    assert llama_unavailable_reason() == "llama-cpp-python non installato"
