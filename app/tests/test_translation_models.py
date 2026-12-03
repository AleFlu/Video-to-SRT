"""
test_translation_models.py — Il modello di traduzione su disco: file .gguf scelto a mano o
nella cache di Hugging Face, spazio libero, llama.cpp assente. Niente download veri.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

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


# ── Modello in base alla memoria del computer ────────────────────────────────

GIB = 1024 ** 3


def _snapshot(tmp_path, key):
    info = tm.MODELS[key]
    snap = (tmp_path / ("models--" + str(info["repo"]).replace("/", "--")) / "snapshots"
            / str(info["revision"]))
    snap.mkdir(parents=True, exist_ok=True)
    (snap / str(info["file"])).write_bytes(b"x")
    return snap / str(info["file"])


def test_catalog_has_three_pinned_gemma4_models():
    assert list(tm.MODELS) == ["gemma-4-E4B-it-Q4_0", "gemma-4-E4B-it-Q8_0",
                               "gemma-4-26B-A4B-it-Q4_0"]
    for key, info in tm.MODELS.items():
        assert info["key"] == key and info["file"] == f"{key}.gguf"
        assert len(str(info["revision"])) == 40 and len(str(info["sha256"])) == 64
    assert tm.MODELS["gemma-4-26B-A4B-it-Q4_0"]["bytes"] == 14_618_145_824
    assert tm.MODEL is tm.MODELS["gemma-4-E4B-it-Q4_0"]      # quello misurato nella fase 0


@pytest.mark.parametrize("ram_gib, key", [
    (8, "gemma-4-E4B-it-Q4_0"), (14, "gemma-4-E4B-it-Q4_0"),
    (15.8, "gemma-4-E4B-it-Q8_0"),        # "16 GB" dichiarati un po' sotto
    (16, "gemma-4-E4B-it-Q8_0"), (18, "gemma-4-E4B-it-Q8_0"),
    (24, "gemma-4-26B-A4B-it-Q4_0"), (64, "gemma-4-26B-A4B-it-Q4_0"),
])
def test_recommended_model_follows_the_memory(ram_gib, key):
    assert tm.recommended_key(int(ram_gib * GIB)) == key


def test_current_model_prefers_the_best_one_already_downloaded(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setitem(tm._ram_cache, "ram", 32 * GIB)
    assert tm.current_key() == "gemma-4-26B-A4B-it-Q4_0"      # niente scaricato: il consigliato
    _snapshot(tmp_path, "gemma-4-E4B-it-Q4_0")
    assert tm.current_key() == "gemma-4-E4B-it-Q4_0"          # quello che c'è, senza riscaricare
    _snapshot(tmp_path, "gemma-4-26B-A4B-it-Q4_0")
    assert tm.current_key() == "gemma-4-26B-A4B-it-Q4_0"
    assert tm.resolve_model("") == tm.cached_path("gemma-4-26B-A4B-it-Q4_0")


def test_a_downloaded_model_too_big_for_this_computer_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setitem(tm._ram_cache, "ram", 8 * GIB)
    _snapshot(tmp_path, "gemma-4-26B-A4B-it-Q4_0")              # cache copiata da un altro Mac
    assert tm.current_key() == "gemma-4-E4B-it-Q4_0"
    assert tm.resolve_model("") is None


def test_space_and_download_size_are_those_of_the_current_model(tmp_path, monkeypatch):
    monkeypatch.setitem(tm._ram_cache, "ram", 32 * GIB)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(tm, "free_bytes", lambda p: 10 * 10 ** 9)
    assert not tm.enough_space(tmp_path)                       # 14,6 GB non ci stanno
    monkeypatch.setitem(tm._ram_cache, "ram", 8 * GIB)
    assert tm.enough_space(tmp_path)


def test_speed_is_remembered_per_model_file():
    assert tm.speed_key(Path("/x/gemma-4-26B-A4B-it-Q4_0.gguf")) == \
        tm.SPEED_SETTINGS_KEY + "gemma-4-26B-A4B-it-Q4_0"
    assert tm.speed_key(None) == tm.SPEED_SETTINGS_KEY + tm.current_key()
    assert tm.default_secs_per_cue("gemma-4-26B-A4B-it-Q4_0") > 0
    assert tm.default_secs_per_cue("mio-modello") == tm.MODEL["secs_per_cue"]
