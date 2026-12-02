"""
test_home_languages.py — Home: lingua del video e dei sottotitoli affiancate, "Altre
impostazioni" chiuse, stima con la traduzione, llama.cpp mancante.
"""

from __future__ import annotations

import sys

import pytest
from PySide6.QtWidgets import QApplication

import platform_support

# Altezza delle righe delle impostazioni misurata prima di questa modifica (commit
# 194422b, offscreen, Home 1280×800, pannello largo 420 px): la Home nuova non deve
# chiedere più altezza di prima
BASELINE = 501


@pytest.fixture
def home(monkeypatch, tmp_path):
    QApplication.instance() or QApplication(sys.argv)
    monkeypatch.setattr(platform_support, "app_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_support, "legacy_cache_dirs", lambda: [])
    from ui.home_widget import HomeWidget
    w = HomeWidget()
    w.resize(1280, 800)
    w.show()
    QApplication.processEvents()
    yield w
    w.close()


def test_home_two_language_combos_and_collapsed_more(home):
    assert home.lang_combo.itemData(0) == "auto"
    assert [home.lang_combo.itemData(i) for i in range(home.lang_combo.count())] == \
        ["auto", "it", "en", "es", "fr", "de"]
    assert [home.target_combo.itemData(i) for i in range(2)] == ["it", ""]
    assert home.lang_combo.y() == home.target_combo.y()          # sulla stessa riga
    assert not home._more_box.is_open() and not home.model_combo.isVisible()
    assert not home.glossary_edit.isVisible() and not home.vad_toggle.isVisible()


def test_more_box_opens_and_is_remembered(home):
    from PySide6.QtCore import QSettings
    home._more_box.set_open(True)
    QApplication.processEvents()
    assert home.model_combo.isVisible() and home.glossary_edit.isVisible()
    assert QSettings("VideoSRT", "v2").value("home/more_settings_open") in (True, "true")
    from ui.home_widget import HomeWidget
    again = HomeWidget()
    assert again._more_box.is_open()


def test_home_min_height_not_taller_than_before(home):
    assert home._rows_needed_height() <= BASELINE


def test_current_and_apply_config_carry_target_language(home):
    from core.transcription_config import TranscriptionConfig
    home.apply_config(TranscriptionConfig(language="en", target_language=""))
    assert home.target_combo.currentData() == ""
    assert home.current_config().target_language == ""
    home.apply_config(TranscriptionConfig(language="en", target_language="it"))
    assert home.current_config().target_language == "it"


def test_llama_missing_shows_reason_only_when_languages_differ(monkeypatch, tmp_path):
    QApplication.instance() or QApplication(sys.argv)
    monkeypatch.setattr(platform_support, "app_cache_dir", lambda: tmp_path)
    import ui.home_widget as hw
    monkeypatch.setattr(hw, "llama_unavailable_reason",
                        lambda: "llama-cpp-python non installato")
    home = hw.HomeWidget()
    home.resize(1280, 800)
    home.show()
    from core.transcription_config import TranscriptionConfig
    home.apply_config(TranscriptionConfig(language="en", target_language="it"))
    QApplication.processEvents()
    assert home._translate_hint.isVisible()
    assert "llama-cpp-python non installato" in home._translate_hint.text()
    home.apply_config(TranscriptionConfig(language="it", target_language="it"))
    QApplication.processEvents()
    assert not home._translate_hint.isVisible()
    # Revisione finale: con i predefiniti (Automatica → Italiano) su Windows/Intel la riga
    # restava sempre; con Automatica non si sa ancora se servirà tradurre
    home.apply_config(TranscriptionConfig(language="auto", target_language="it"))
    QApplication.processEvents()
    assert not home._translate_hint.isVisible()
    home.close()


def test_estimate_adds_translation_when_languages_differ(home, monkeypatch, tmp_path):
    import ui.home_widget as hw
    monkeypatch.setattr(hw, "llama_unavailable_reason", lambda: "")
    monkeypatch.setattr(hw, "_media_minutes", lambda path: 10.0, raising=False)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x" * 10)
    from core.transcription_config import TranscriptionConfig
    home.apply_config(TranscriptionConfig(language="it", target_language="it"))
    home._on_file_selected(str(clip))
    same = home._estimate_lbl.text()
    home.apply_config(TranscriptionConfig(language="en", target_language="it"))
    home._update_estimate()
    assert home._estimate_lbl.text() != same and "min" in home._estimate_lbl.text()


def test_estimate_without_llama_adds_no_translation(home, monkeypatch, tmp_path):
    import ui.home_widget as hw
    monkeypatch.setattr(hw, "_media_minutes", lambda path: 10.0, raising=False)
    monkeypatch.setattr(hw, "llama_unavailable_reason",
                        lambda: "llama-cpp-python non installato")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x" * 10)
    from core.transcription_config import TranscriptionConfig
    home.apply_config(TranscriptionConfig(language="it", target_language="it"))
    home._on_file_selected(str(clip))
    same = home._estimate_lbl.text()
    home.apply_config(TranscriptionConfig(language="en", target_language="it"))
    home._update_estimate()
    assert home._estimate_lbl.text() == same          # la traduzione non si farà


def test_more_settings_background_matches_the_panel(monkeypatch, tmp_path):
    """Aperte, le "Altre impostazioni" hanno lo sfondo del pannello: prima il contenitore
    prendeva il fondo generico dell'app (più scuro) e il pannello sembrava a chiazze."""
    from PySide6.QtCore import QPoint

    from ui import theme
    app = QApplication.instance() or QApplication(sys.argv)
    monkeypatch.setattr(platform_support, "app_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_support, "legacy_cache_dirs", lambda: [])
    old_ss, old_pal, old_theme = app.styleSheet(), app.palette(), theme.get_theme()
    theme.apply_theme(app, "dark")
    try:
        from ui.home_widget import HomeWidget
        w = HomeWidget()
        w.resize(1280, 800)
        w._more_box.set_open(True)
        w.show()
        QApplication.processEvents()
        card = w._settings_card
        img = card.grab().toImage()
        row = w.model_combo.parentWidget()             # riga "Modello Whisper"
        # margine superiore della riga: lì si vede solo lo sfondo dietro
        p = row.mapTo(card, QPoint(row.width() // 2, 4))
        assert img.pixelColor(p).name() == theme.c("panel", "dark")
        w.close()
    finally:
        app.setStyleSheet(old_ss)
        app.setPalette(old_pal)
        theme.set_theme(old_theme)


def test_drop_zone_click_lets_you_pick_an_srt(home, monkeypatch, tmp_path):
    """Col clic sulla zona di rilascio l'SRT si sceglie e si apre nell'editor, come quando
    lo si trascina: prima il filtro mostrava solo video e audio e l'SRT restava grigio."""
    from PySide6.QtWidgets import QFileDialog
    srt = tmp_path / "scena.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi.\n", encoding="utf-8")
    filters = []

    def fake_open(parent, title, directory, flt, *a, **k):
        filters.append(flt)
        return str(srt), ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(fake_open))
    opened, selected, errors = [], [], []
    home.drop.open_requested.connect(opened.append)
    home.drop.file_selected.connect(selected.append)
    home.drop.file_error.connect(errors.append)
    home.drop._open_dialog()
    first = filters[0].split(";;")[0]
    assert "*.srt" in first and "*.mp4" in first      # il filtro proposto li mostra entrambi
    assert opened == [str(srt)] and selected == [] and errors == []
