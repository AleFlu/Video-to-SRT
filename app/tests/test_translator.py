"""
test_translator.py — Il motore di traduzione: formato dei turni di Gemma 4 e traduttore
finto per i test. ``LlamaTranslator`` si prova a mano (serve il modello).
"""

from __future__ import annotations

import pytest

from core.translator import FakeTranslator, gemma4_turn


def test_gemma4_turn_format():
    assert gemma4_turn("ciao") == "<|turn>user\nciao<turn|>\n<|turn>model\n"


def test_fake_translator_answers_with_given_function():
    seen = []
    t = FakeTranslator(lambda p: seen.append(p) or "1. ok")
    assert t.complete("prompt") == "1. ok"
    assert seen == ["prompt"]
    t.close()
    assert t.closed


class _FakeLlama:
    """llama_cpp.Llama finto: architettura data, registra le chiamate."""
    calls: list = []
    architecture = "gemma4"
    init_kw: dict = {}

    def __init__(self, model_path, **kw):
        _FakeLlama.init_kw = kw
        self.metadata = {"general.architecture": type(self).architecture}

    def create_completion(self, prompt, **kw):
        _FakeLlama.calls.append(("completion", prompt))
        return {"choices": [{"text": "1. ciao"}]}

    def create_chat_completion(self, messages, **kw):
        _FakeLlama.calls.append(("chat", messages))
        return {"choices": [{"message": {"content": "1. ciao"}}]}

    def close(self):
        pass


def _llama(monkeypatch, architecture):
    import sys
    import types
    _FakeLlama.calls = []
    _FakeLlama.architecture = architecture
    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(Llama=_FakeLlama))
    from core.translator import LlamaTranslator
    return LlamaTranslator("m.gguf")


def test_gemma4_uses_its_turns(monkeypatch):
    t = _llama(monkeypatch, "gemma4")
    assert t.complete("traduci") == "1. ciao"
    assert _FakeLlama.calls == [("completion", gemma4_turn("traduci"))]


def test_model_loads_on_the_gpu_with_flash_attention(monkeypatch):
    # misurato su M1 8 GB: circa il 12 % più veloce, testo identico parola per parola
    _llama(monkeypatch, "gemma4")
    assert _FakeLlama.init_kw["flash_attn"] is True
    assert _FakeLlama.init_kw["n_gpu_layers"] == -1


def test_another_gguf_uses_its_own_chat_template(monkeypatch):
    # un .gguf scelto a mano (Llama, Qwen…): i turni di Gemma gli farebbero dire assurdità
    t = _llama(monkeypatch, "qwen3")
    assert t.complete("traduci") == "1. ciao"
    assert _FakeLlama.calls == [("chat", [{"role": "user", "content": "traduci"}])]


class _StoppingLlama(_FakeLlama):
    """Genera finché il criterio di arresto non dice basta (come llama.cpp, a ogni token)."""

    def create_completion(self, prompt, **kw):
        stop = kw.get("stopping_criteria")
        text = ""
        for token in ("1.", " ciao", " a", " tutti"):
            if stop is not None and stop([], []):
                break
            text += token
        return {"choices": [{"text": text}]}


def test_interrupting_stops_the_generation_in_the_middle(monkeypatch):
    """Interrompi non aspetta la fine del blocco (fino a ~40 s su 8 GB): il modello si
    ferma al token dopo, e la risposta a metà non si usa."""
    import sys
    import types
    from core.translator import LlamaTranslator, TranslationStopped
    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(Llama=_StoppingLlama))
    monkeypatch.setattr(_FakeLlama, "architecture", "gemma4")
    t = LlamaTranslator("m.gguf")
    stop = {"now": False}
    t.stop_when(lambda: stop["now"])
    assert t.complete("traduci") == "1. ciao a tutti"
    stop["now"] = True
    with pytest.raises(TranslationStopped):
        t.complete("traduci")
