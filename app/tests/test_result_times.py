"""
test_result_times.py — La schermata finale mostra gli stessi tempi dell'editor.

Bug: l'anteprima della schermata finale troncava i millisecondi (8,44 s → 00:08.439) mentre
editor ed SRT li arrotondano (00:08.440); oltre l'ora i minuti arrivavano a 75.
"""

from __future__ import annotations

from core.subtitle_table_model import format_timestamp
from ui.result_widget import _fmt_ts


def test_result_times_match_the_editor():
    for t in (8.44, 9.517, 0.0, 59.9995, 4500.25):
        assert _fmt_ts(t) == format_timestamp(t)
    assert _fmt_ts(8.44) == "00:08.440"
    assert _fmt_ts(4500.25) == "1:15:00.250"
