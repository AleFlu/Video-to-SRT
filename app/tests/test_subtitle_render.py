"""
test_subtitle_render.py — Un solo disegno dei sottotitoli: l'anteprima dell'editor mostra il
sottotitolo con le stesse proporzioni, posizione e a capo del video esportato.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtCore import QRect, QSize
from PySide6.QtGui import QColor, QImage, QPainter

from core import subtitle_render as r


@pytest.fixture(autouse=True)
def _app_fonts(app):
    """IBM Plex registrati come fa l'app all'avvio: senza, Qt ripiega su un altro font, e con
    la piattaforma offscreen di Windows quel ripiego non si rimpicciolisce in proporzione
    (anteprima più stretta dell'export, sotto metà scala il testo non si disegna)."""
    from ui import fonts
    assert fonts.load_app_fonts()


def _bright_box(img: QImage, threshold: int = 160):
    """Rettangolo dei pixel chiari (il testo bianco), None se non ce ne sono."""
    img = img.convertToFormat(QImage.Format_ARGB32)
    xs, ys = [], []
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() > 128 and min(c.red(), c.green(), c.blue()) > threshold:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return QRect(min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def _exported_on_black(text: str, frame: QSize, rect, caption=None) -> QImage:
    """Il fotogramma esportato (sottotitolo sopra il nero), ridotto al rettangolo ``rect``
    del video nella vista: è quello che l'anteprima deve mostrare."""
    frame_img = QImage(frame, QImage.Format_ARGB32_Premultiplied)
    frame_img.fill(QColor(0, 0, 0))
    p = QPainter(frame_img)
    p.drawImage(0, 0, r.render_subtitle(text, frame.width(), frame.height(), caption))
    p.end()
    return frame_img.scaled(round(rect.width()), round(rect.height()))


def test_video_rect_keeps_proportions_and_centres():
    # reel 9:16 in un monitor largo: bande nere ai lati
    rect = r.video_rect(1200, 600, 1080, 1920)
    assert rect.height() == pytest.approx(600)
    assert rect.width() == pytest.approx(337.5)
    assert rect.left() == pytest.approx((1200 - 337.5) / 2)
    # video 16:9 in un monitor alto: bande sopra e sotto
    rect = r.video_rect(400, 600, 1920, 1080)
    assert rect.width() == pytest.approx(400)
    assert rect.top() == pytest.approx((600 - 225) / 2)


def test_video_rect_without_frame_size_is_the_whole_view():
    assert r.video_rect(300, 200, 0, 0).getRect() == (0, 0, 300, 200)


@pytest.mark.parametrize("style", sorted(r.CAPTION_STYLES))
@pytest.mark.parametrize("view, frame", [
    (QSize(1200, 600), QSize(1080, 1920)),   # reel nel monitor dell'editor
    (QSize(640, 480), QSize(1920, 1080)),    # film in un monitor quasi 4:3
])
def test_preview_matches_exported_frame(app, view, frame, style):
    """L'anteprima e il video esportato mettono il testo nello stesso punto, in proporzione,
    con ogni stile."""
    from ui.preview_area import _VideoPlayerView
    text = "Ciao a tutti, oggi parliamo di sottotitoli"
    caption = r.CAPTION_STYLES[style]
    w = _VideoPlayerView()
    w.frame_size = lambda: (frame.width(), frame.height())
    w.resize(view)
    w.set_caption_style(caption)
    w.set_text(text)
    shown = w.viewport().grab().toImage()
    shown_box = _bright_box(shown)

    rect = r.video_rect(shown.width(), shown.height(), frame.width(), frame.height())
    expected = _bright_box(_exported_on_black(text, frame, rect, caption))
    assert shown_box is not None and expected is not None
    expected.translate(round(rect.left()), round(rect.top()))
    # stesso rettangolo del testo, a meno dell'antialiasing (2 px)
    for got, want in zip(shown_box.getRect(), expected.getRect()):
        assert abs(got - want) <= 2, (shown_box, expected)
    # il testo sta dentro il video, mai sulle bande nere
    assert rect.toRect().adjusted(-1, -1, 1, 1).contains(shown_box)


def test_preview_before_the_video_size_is_known_uses_the_view(app):
    from ui.preview_area import _VideoPlayerView
    w = _VideoPlayerView()
    w.resize(QSize(400, 300))
    assert w.frame_size() == (0, 0)
    w.set_text("Prova")
    box = _bright_box(w.viewport().grab().toImage())
    style = r.style_for(400, 300)
    assert box is not None
    assert box.bottom() < 300 - style.bottom_margin


def _count(img: QImage, pred) -> int:
    img = img.convertToFormat(QImage.Format_ARGB32)
    return sum(1 for y in range(0, img.height(), 2) for x in range(0, img.width(), 2)
               if pred(img.pixelColor(x, y)))


def _yellow(c) -> bool:
    return c.alpha() > 200 and c.red() > 200 and c.green() > 160 and c.blue() < 90


def test_highlight_style_paints_only_the_active_word_yellow(app):
    style = r.CAPTION_STYLES["evidenza"]
    plain = r.render_subtitle("ciao a tutti", 540, 960, style)
    first = r.render_subtitle("ciao a tutti", 540, 960, style, active=0)
    last = r.render_subtitle("ciao a tutti", 540, 960, style, active=2)
    assert _count(plain, _yellow) == 0
    assert 0 < _count(first, _yellow) < _count(last, _yellow)     # "tutti" è più lunga
    # gli stili senza evidenziazione ignorano la parola attiva
    classic = r.render_subtitle("ciao a tutti", 540, 960, r.CAPTION_STYLES["classico"], 2)
    assert _count(classic, _yellow) == 0


def test_outline_styles_have_no_dark_box(app):
    box = r.render_subtitle("ciao a tutti", 540, 960, r.CAPTION_STYLES["grande"])
    outline = r.render_subtitle("ciao a tutti", 540, 960, r.CAPTION_STYLES["contorno"])
    semi = lambda c: 120 < c.alpha() < 230 and c.red() < 30   # noqa: E731 (riquadro)
    assert _count(box, semi) > 200
    assert _count(outline, semi) < _count(box, semi) / 10


def test_bigger_styles_are_bigger(app):
    assert r.style_for(1080, 1920, r.CAPTION_STYLES["evidenza"]).font_px > \
        r.style_for(1080, 1920, r.CAPTION_STYLES["classico"]).font_px


def test_unknown_style_falls_back_and_reel_starts_highlighted():
    assert r.caption_style("inesistente").key == r.DEFAULT_STYLE
    assert r.default_caption_style("reel") == "evidenza"
    assert r.default_caption_style("film") == "classico"


def test_preview_highlights_the_word_being_said(app):
    from core.subtitle_model import Subtitle
    from ui.preview_area import PreviewArea
    area = PreviewArea()
    area.set_caption_style("evidenza")
    sub = Subtitle(1.0, 3.0, "ciao a tutti",
                   words=((1.0, 1.4, "ciao"), (1.5, 1.7, "a"), (1.8, 2.4, "tutti")))
    area._set_overlay_subs([sub])
    shown = []

    class _Overlay:
        def set_text(self, text, active=-1):
            shown.append((text, active))

        def set_caption_style(self, caption):
            pass

    area._subtitle_overlay = _Overlay()
    area._mode = "video"
    area._monitor_stack.setCurrentIndex(0)
    for ms in (1100, 1600, 2900):
        area._update_subtitle_overlay(ms)
    assert [a for _t, a in shown[-3:]] == [0, 1, 2]
