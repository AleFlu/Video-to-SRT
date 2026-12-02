"""
test_translator.py — Il motore di traduzione: formato dei turni di Gemma 4 e traduttore
finto per i test. ``LlamaTranslator`` si prova a mano (serve il modello).
"""

from __future__ import annotations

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
