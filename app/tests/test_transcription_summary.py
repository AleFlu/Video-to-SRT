"""
test_transcription_summary.py — Formato (film o reel) e voci scelte restano sott'occhio:
nel riepilogo della trascrizione in corso e nell'editor, anche dopo aver riaperto il
progetto .v2srt.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtWidgets import QApplication

from core.subtitle_model import Subtitle, SubtitleProject
from core.transcription_config import (
    ReadabilityLimits, TranscriptionConfig, format_name, project_summary, speakers_name,
)
from core.v2srt_io import load_project, save_project


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.mark.parametrize("fmt, name", [
    ("film", "Film"), ("reel", "Reel"), ("dinamico", "Reel dinamico"), ("", ""),
])
def test_format_name(fmt, name):
    assert format_name(fmt) == name


@pytest.mark.parametrize("speakers, name", [
    ("off", "1 voce"), ("auto", "voci automatiche"), ("2", "2 voci"), ("", ""),
])
def test_speakers_name(speakers, name):
    assert speakers_name(speakers) == name


def test_project_summary_is_empty_for_imported_subtitles():
    assert project_summary("film", "2") == "Film · 2 voci"
    assert project_summary("dinamico", "off") == "Reel dinamico · 1 voce"
    assert project_summary("", "") == ""          # SRT importato: non si sa


def test_project_summary_names_a_video_in_several_languages():
    assert project_summary("film", "off", "en", "it") == "Film · 1 voce · en → it"
    assert project_summary("film", "off", "mul", "it") == "Film · 1 voce · più lingue → it"


def test_v2srt_keeps_format_and_speakers(tmp_path):
    project = SubtitleProject(source_path="/tmp/v.mp4", subtitles=[Subtitle(0, 1, "Ciao")],
                              subtitle_format="reel", speakers_setting="auto")
    path = tmp_path / "p.v2srt"
    save_project(project, str(path))
    loaded, _ = load_project(str(path))
    assert (loaded.subtitle_format, loaded.speakers_setting) == ("reel", "auto")
    # progetti vecchi senza questi campi: non noti
    save_project(SubtitleProject(subtitles=[Subtitle(0, 1, "Ciao")]), str(path))
    loaded, _ = load_project(str(path))
    assert (loaded.subtitle_format, loaded.speakers_setting) == ("", "")


def test_progress_summary_shows_model_format_voices_and_vad():
    """Solo ciò che serve: modello, film o reel, voci, VAD (niente dimensione né lingua)."""
    from ui.progress_widget import settings_summary
    cfg = TranscriptionConfig(readability=ReadabilityLimits().with_format("reel"),
                              speakers="2")
    text = settings_summary({"model_size": "large-v3", "vad_filter": True}, cfg)
    assert text == "large-v3  ·  Reel  ·  2 voci  ·  VAD attivo"
    text = settings_summary({"model_size": "small", "vad_filter": False}, None)
    assert text == "small  ·  Film  ·  1 voce  ·  VAD disattivo"


@pytest.fixture
def project(app):
    from ui.project_widget import ProjectWidget
    pw = ProjectWidget(1, ffmpeg_ok=True, model_ok=True)
    yield pw
    pw.teardown()
    pw._export_panel.close()
    pw.deleteLater()


def test_editor_shows_how_it_was_transcribed(project, tmp_path):
    label = project.workspace.timeline.project_info_label
    shown = project.workspace.timeline._project_info_action.isVisible
    project._pending_config = TranscriptionConfig(
        readability=ReadabilityLimits().with_format("dinamico"), speakers="3")
    project._on_transcription_done([{"start": 0.0, "end": 1.0, "text": "ciao"}],
                                   "/tmp/video.mp4")
    assert label.text() == "Reel dinamico · 3 voci"
    assert shown()
    assert (project.project.subtitle_format, project.project.speakers_setting) == \
        ("dinamico", "3")

    # riaperto dal .v2srt: si legge ancora
    path = tmp_path / "p.v2srt"
    save_project(project.project, str(path))
    project._reset_project()
    assert not shown()
    project.load_v2srt(str(path))
    assert label.text() == "Reel dinamico · 3 voci"

    # SRT importato: non si sa come è stato trascritto, l'etichetta sparisce
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nciao\n\n", encoding="utf-8")
    project.workspace.mark_saved()
    project._load_srt(str(srt))
    assert not shown()
