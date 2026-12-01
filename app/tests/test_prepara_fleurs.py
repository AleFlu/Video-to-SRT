"""
test_prepara_fleurs.py — Clip FLEURS in un'altra lingua con il riferimento tradotto
(``tools/prepara_fleurs.py``): le frasi si abbinano per id FLEURS.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from prepara_fleurs import parallel_text  # noqa: E402


def test_parallel_text_matches_by_fleurs_id():
    en = [["7", "a.wav", "Hello."], ["8", "b.wav", "Bye."]]
    it = [["7", "x.wav", "Ciao."]]
    assert parallel_text(en, it) == {"a.wav": ("Hello.", "Ciao.")}


def test_parallel_text_skips_short_rows():
    assert parallel_text([["7", "a.wav"]], [["7", "x.wav", "Ciao."]]) == {}
