"""test_subtitle_model.py — Test per core/subtitle_model.py"""

import pytest
from core.subtitle_model import Subtitle, SubtitleProject


# ── Subtitle ──────────────────────────────────────────────────────────────────

def test_subtitle_duration():
    s = Subtitle(start=1.0, end=4.5, text="x")
    assert s.duration == pytest.approx(3.5)

def test_subtitle_duration_zero_if_end_before_start():
    s = Subtitle(start=5.0, end=3.0, text="x")
    assert s.duration == 0.0

def test_subtitle_to_dict():
    s = Subtitle(start=1.0, end=2.0, text="Ciao")
    d = s.to_dict()
    assert d == {"start": 1.0, "end": 2.0, "text": "Ciao"}

def test_subtitle_from_dict():
    d = {"start": "1.5", "end": "3.0", "text": " Testo ", "confidence": "0.8"}
    s = Subtitle.from_dict(d)
    assert s.start == pytest.approx(1.5)
    assert s.end   == pytest.approx(3.0)
    assert s.text  == "Testo"
    assert s.confidence == pytest.approx(0.8)

def test_subtitle_from_dict_default_confidence():
    s = Subtitle.from_dict({"start": 0.0, "end": 1.0, "text": "x"})
    assert s.confidence == pytest.approx(1.0)

def test_subtitle_roundtrip():
    original = Subtitle(start=12.345, end=67.89, text="Prova")
    recovered = Subtitle.from_dict(original.to_dict())
    assert recovered.start == pytest.approx(original.start)
    assert recovered.end   == pytest.approx(original.end)
    assert recovered.text  == original.text


# ── SubtitleProject ───────────────────────────────────────────────────────────

def test_project_clear():
    p = SubtitleProject()
    p.source_path = "/some/path.mp4"
    p.subtitles = [Subtitle(0, 1, "x")]
    p.modified = True
    p.clear()
    assert p.source_path == ""
    assert p.subtitles == []
    assert p.modified is False

def test_project_load_from_segments():
    segments = [
        {"start": 0.0, "end": 1.0, "text": "Prima"},
        {"start": 2.0, "end": 3.0, "text": "Seconda"},
    ]
    p = SubtitleProject()
    p.load_from_segments(segments, "/video.mp4")
    assert p.source_path == "/video.mp4"
    assert len(p.subtitles) == 2
    assert p.subtitles[0].text == "Prima"
    assert p.modified is False

def test_project_load_from_segments_empty():
    p = SubtitleProject()
    p.load_from_segments([], "/video.mp4")
    assert p.subtitles == []
    assert p.source_path == "/video.mp4"


# ── Task 4 ────────────────────────────────────────────────────────────────────

def test_to_dict_includes_confidence_only_if_not_one():
    assert "confidence" not in Subtitle(0, 1, "x").to_dict()
    assert Subtitle(0, 1, "x", confidence=0.5).to_dict()["confidence"] == 0.5

def test_from_dict_missing_start_raises_clear_error():
    with pytest.raises(ValueError, match="start"):
        Subtitle.from_dict({"end": 1, "text": "x"})
    with pytest.raises(ValueError, match="end"):
        Subtitle.from_dict({"start": 1, "text": "x"})

def test_from_dict_tolerates_missing_keys_and_strings():
    s = Subtitle.from_dict({"start": "1", "end": "2"})
    assert s.text == "" and s.confidence == 1.0
    s = Subtitle.from_dict({"start": 1, "end": 2, "text": None, "confidence": None})
    assert s.text == "" and s.confidence == 1.0

def test_from_dict_non_numeric_raises_valueerror():
    with pytest.raises(ValueError):
        Subtitle.from_dict({"start": "abc", "end": 2})

def test_project_source_path_is_string():
    assert SubtitleProject().source_path == ""
    p = SubtitleProject(source_path=None)
    assert p.source_path == ""


# ── Traduzione: testo originale ───────────────────────────────────────────────

def test_translated_moves_asr_fields_to_source():
    from core.subtitle_model import translated
    s = Subtitle(1.0, 2.0, "Hello there.", asr_text="Hello there.", uncertain=("there",),
                 words=((1.0, 1.4, "Hello"), (1.5, 2.0, "there.")), speakers=("1",))
    t = translated(s, "Ciao a tutti.")
    assert (t.start, t.end, t.speakers) == (1.0, 2.0, ("1",))
    assert t.text == "Ciao a tutti." and t.asr_text == ""
    assert t.words == () and t.uncertain == ()
    assert t.source_text == "Hello there." and t.source_words == s.words
    assert t.source_uncertain == ("there",)
    assert translated(t, "Salve.").source_text == "Hello there."   # ritradurre dall'originale


def test_source_fields_roundtrip_in_dict_only_when_set():
    from core.subtitle_model import translated
    assert "source_text" not in Subtitle(0, 1, "x").to_dict()
    t = translated(Subtitle(0, 1, "Hi.", words=((0.0, 1.0, "Hi."),), uncertain=("Hi.",)),
                   "Ciao.")
    back = Subtitle.from_dict(t.to_dict())
    assert back.source_text == "Hi." and back.source_words == ((0.0, 1.0, "Hi."),)
    assert back.source_uncertain == ("Hi.",)


def test_project_is_translated_and_clear_resets_languages():
    from core.subtitle_model import translated
    p = SubtitleProject(subtitles=[Subtitle(0, 1, "x")])
    assert not p.is_translated()
    p.subtitles = [translated(Subtitle(0, 1, "Hi."), "Ciao.")]
    p.source_language, p.target_language, p.translation_model = "en", "it", "m"
    assert p.is_translated()
    p.clear()
    assert (p.source_language, p.target_language, p.translation_model) == ("", "", "")
