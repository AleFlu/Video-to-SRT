"""
test_dialogues.py — Chi parla: turni → voci delle parole → tagli ai cambi di voce e
sottotitoli di dialogo ("- …\\n- …", guida Netflix italiana); voci nel progetto.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.diarization import Turn, _relabel, assign_speakers, missing_models, speaker_at
from core.srt_io import subtitles_to_srt
from core.subtitle_layout import (
    LayoutRules, Word, dialogue_text, is_dialogue, layout, make_dialogues, segment,
)
from core.subtitle_model import Subtitle, SubtitleProject, parse_speakers
from core.v2srt_io import load_project, save_project

REEL = LayoutRules(max_chars_per_line=32, max_lines=1, max_duration_s=4.0)


def _words(spec):
    """[(testo, inizio, fine, voce)] → parole con lo spazio iniziale di Whisper."""
    return [Word(" " + t, s, e, 0.9, speaker=v) for t, s, e, v in spec]


def _sentence(text, start, speaker, step=0.3):
    return [(w, start + k * step, start + k * step + step * 0.8, speaker)
            for k, w in enumerate(text.split())]


# ── Turni e voci delle parole ────────────────────────────────────────────────

def test_speakers_numbered_by_first_appearance():
    turns = _relabel([(5.0, 6.0, 0), (1.0, 2.0, 3), (2.5, 3.0, 0), (3.0, 3.0, 7)])
    assert turns == [Turn(1.0, 2.0, "1"), Turn(2.5, 3.0, "2"), Turn(5.0, 6.0, "2")]


def test_word_takes_turn_with_most_overlap_or_nearest():
    turns = [Turn(0.0, 2.0, "1"), Turn(1.8, 4.0, "2")]
    assert speaker_at(1.7, 2.3, turns) == "2"         # 0,3 s con "1", 0,5 s con "2"
    assert speaker_at(4.2, 4.4, turns) == "2"         # fuori, ma entro 0,5 s
    assert speaker_at(6.0, 6.5, turns) is None        # troppo lontano
    words = _words([("ciao", 0.1, 0.4, None), ("lontano", 9.0, 9.5, None)])
    assign_speakers(words, turns)
    assert [w.speaker for w in words] == ["1", None]


def test_models_missing_without_folder(tmp_path):
    assert missing_models(None) and missing_models(str(tmp_path))


# ── Tagli ai cambi di voce ───────────────────────────────────────────────────

def test_speaker_change_always_cuts_even_without_pause():
    words = _words(_sentence("Allora ci vediamo domani mattina", 0.0, "1")
                   + _sentence("va bene a che ora", 1.5, "2"))
    subs = segment(words, set())
    assert [s["text"] for s in subs] == ["Allora ci vediamo domani mattina", "va bene a che ora"]
    assert [s["speakers"] for s in subs] == [("1",), ("2",)]


def test_unknown_speakers_change_nothing():
    words = _words(_sentence("Allora ci vediamo domani mattina va bene", 0.0, None))
    subs = segment(words, set())
    assert len(subs) == 1 and "speakers" not in subs[0]


def test_layout_without_turns_is_unchanged():
    seg = {"start": 0.0, "end": 3.0, "text": "Ciao a tutti.", "words": [
        {"word": " Ciao", "start": 0.0, "end": 0.4, "probability": 0.9},
        {"word": " a", "start": 0.5, "end": 0.6, "probability": 0.9},
        {"word": " tutti.", "start": 0.7, "end": 1.1, "probability": 0.9}]}
    assert layout([seg]) == layout([seg], turns=())


# ── Dialoghi ─────────────────────────────────────────────────────────────────

def _exchange(first="Arrivi?", second="Tra un minuto.", gap=0.3):
    a = _sentence(first, 0.0, "1")
    start_b = a[-1][2] + gap
    return _words(a + _sentence(second, start_b, "2"))


def test_quick_exchange_becomes_a_dialogue():
    subs = make_dialogues(segment(_exchange(), set()))
    assert len(subs) == 1
    assert subs[0]["text"] == "- Arrivi?\n- Tra un minuto."
    assert subs[0]["speakers"] == ("1", "2")
    assert is_dialogue(subs[0]["text"])


def test_dialogue_keeps_the_words_of_both_lines():
    """Le parole con i tempi (evidenziazione, riallineamento) restano tutte nel dialogo."""
    subs = make_dialogues(segment(_exchange(), set()))
    assert [w[2] for w in subs[0]["words"]] == ["Arrivi?", "Tra", "un", "minuto."]


def test_dialogue_via_layout_with_turns():
    seg = {"start": 0.0, "end": 2.0, "text": "Arrivi? Tra un minuto.", "words": [
        {"word": " Arrivi?", "start": 0.0, "end": 0.5, "probability": 0.9},
        {"word": " Tra", "start": 0.8, "end": 1.0, "probability": 0.9},
        {"word": " un", "start": 1.0, "end": 1.1, "probability": 0.9},
        {"word": " minuto.", "start": 1.1, "end": 1.6, "probability": 0.9}]}
    subs = layout([seg], turns=[Turn(0.0, 0.6, "1"), Turn(0.7, 1.7, "2")])
    assert [s["text"] for s in subs] == ["- Arrivi?\n- Tra un minuto."]
    assert subs[0]["end"] > 1.6


def test_lines_readable_alone_stay_separate():
    """Due battute che entrano in una riga ma si leggono bene da sole (≥ 1,5 s, ≤ 17 CPS):
    due sottotitoli, più sincroni con il parlato."""
    a = _sentence("Ci vediamo dopo pranzo allora.", 0.0, "1", step=0.4)
    b = _sentence("Va bene, ti aspetto qui.", a[-1][2] + 0.3, "2", step=0.4)
    subs = make_dialogues(segment(_words(a + b), set()))
    assert len(subs) == 2 and not any(is_dialogue(s["text"]) for s in subs)


def test_lines_too_long_for_one_line_stay_separate():
    words = _exchange("Domani mattina passo a prendere tutto io.", "Va bene.")
    assert len(make_dialogues(segment(words, set()))) == 2


def test_no_dialogue_when_a_line_is_not_a_full_sentence_or_too_far():
    assert len(make_dialogues(segment(_exchange("Arrivi", "Tra un minuto."), set()))) == 2
    assert len(make_dialogues(segment(_exchange(gap=1.5), set()))) == 2


def test_no_dialogue_when_a_turn_continues():
    words = _exchange() + _words(_sentence("E tu che fai stasera?", 4.0, "2"))
    subs = make_dialogues(segment(words, set()))
    assert not any(is_dialogue(s["text"]) for s in subs)


def test_reels_never_have_dialogues():
    subs = make_dialogues(segment(_exchange(), set(), REEL), REEL)
    assert len(subs) == 2


def test_dialogue_text_and_export_keep_one_speaker_per_line():
    text = dialogue_text(["- Arrivi?", "Tra un minuto."])
    assert text == "- Arrivi?\n- Tra un minuto."
    assert not is_dialogue("Solo una riga") and not is_dialogue("Prima riga\nseconda")
    srt = subtitles_to_srt([Subtitle(0.0, 2.0, text, speakers=("1", "2"))], max_chars=10)
    assert "- Arrivi?\n- Tra un minuto." in srt


# ── Voci nel progetto ────────────────────────────────────────────────────────

def test_speakers_round_trip_in_dict_and_project(tmp_path):
    sub = Subtitle(0.0, 1.0, "Ciao.", speakers=("2",))
    assert sub.to_dict()["speakers"] == ["2"]
    assert Subtitle.from_dict(sub.to_dict()).speakers == ("2",)
    assert "speakers" not in Subtitle(0.0, 1.0, "x").to_dict()
    assert parse_speakers([1, "2"]) == ("1", "2")
    assert parse_speakers("1") == () and parse_speakers([True]) == () and parse_speakers([""]) == ()

    project = SubtitleProject(source_path="/v.mp4", subtitles=[sub],
                              speaker_names={"2": "Ema"})
    path = str(tmp_path / "p.v2srt")
    save_project(project, path)
    loaded, _ = load_project(path)
    assert loaded.subtitles[0].speakers == ("2",)
    assert loaded.speaker_names == {"2": "Ema"}
    assert loaded.speaker_label("2") == "Ema" and loaded.speaker_label("1") == "Persona 1"
    assert loaded.speakers_used() == ["2"]


# ── Motore ───────────────────────────────────────────────────────────────────

def test_engine_finds_speakers_only_when_asked(monkeypatch):
    import engine
    from core import diarization
    from core.transcription_config import TranscriptionConfig
    calls, messages, steps = [], [], []
    monkeypatch.setattr(diarization, "diarize",
                        lambda pcm, **kw: calls.append(kw) or [Turn(0.0, 1.0, "1")])
    assert engine._find_speakers([0.0], TranscriptionConfig(), None, messages.append,
                                 steps.append) == []
    assert calls == []
    turns = engine._find_speakers([0.0], TranscriptionConfig(speakers="3"), None,
                                  messages.append, steps.append)
    assert turns == [Turn(0.0, 1.0, "1")] and calls[0]["num_speakers"] == 3
    assert messages[-1] == "Persone che parlano: 1" and steps[-1] == 0.97
    engine._find_speakers([0.0], TranscriptionConfig(speakers="auto"), None,
                          messages.append, steps.append)
    assert calls[-1]["num_speakers"] is None


def test_engine_goes_on_without_speakers_when_diarization_fails(monkeypatch):
    import engine
    from core import diarization
    from core.transcription_config import TranscriptionConfig

    def broken(pcm, **kw):
        raise diarization.DiarizationUnavailable("modelli mancanti: x")

    monkeypatch.setattr(diarization, "diarize", broken)
    messages = []
    config = TranscriptionConfig(speakers="auto")
    assert engine._find_speakers([0.0], config, None, messages.append, lambda p: None) == []
    assert "modelli mancanti" in messages[-1]
    assert engine._find_speakers(None, config, None, messages.append, lambda p: None) == []
    assert "audio non leggibile" in messages[-1]


def test_config_speakers_values():
    import pytest
    from core.transcription_config import TranscriptionConfig
    assert TranscriptionConfig().speakers == "off" and not TranscriptionConfig().find_speakers
    assert TranscriptionConfig(speakers=2).speakers == "2"
    assert TranscriptionConfig(speakers="AUTO").num_speakers is None
    for bad in ("7", "1", True, None, "tanti"):
        with pytest.raises(ValueError):
            TranscriptionConfig(speakers=bad)
    data = TranscriptionConfig(speakers="4").to_dict()
    assert data["transcription"]["speakers"] == "4"
    assert TranscriptionConfig.from_dict(data).speakers == "4"


# ── Correzione delle voci (diarizzazione rumorosa) ───────────────────────────

def test_short_blip_takes_the_voice_around_it():
    """Caso reale (Cappato): "se devi" di un'altra voce dentro una frase."""
    from core.subtitle_layout import smooth_speakers
    words = _words(_sentence("o vorresti magari partecipare", 0.0, "2")
                   + _sentence("se devi", 1.2, "1")
                   + _sentence("parlare con i cittadini.", 1.8, "2"))
    smooth_speakers(words)
    assert {w.speaker for w in words} == {"2"}


def test_change_mid_phrase_moves_to_nearest_punctuation():
    """Caso reale: "…e che devi passare, è la | democrazia che viene superata.\""""
    from core.subtitle_layout import smooth_speakers
    words = _words(_sentence("eccetera, e che devi passare, è la", 0.0, "2")
                   + _sentence("democrazia che viene superata.", 2.1, "1"))
    smooth_speakers(words)
    subs = segment(words, set())
    assert [(s["text"], s["speakers"]) for s in subs] == [
        ("eccetera, e che devi passare,", ("2",)),
        ("è la democrazia che viene superata.", ("1",))]


def test_credible_changes_stay_put():
    from core.subtitle_layout import smooth_speakers
    words = _exchange()
    before = [w.speaker for w in words]
    smooth_speakers(words)
    assert [w.speaker for w in words] == before
