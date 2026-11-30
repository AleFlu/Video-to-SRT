"""
subtitle_render.py — Disegno dei sottotitoli sopra il video: uno solo per l'anteprima
dell'editor e per il video esportato con i sottotitoli impressi (``core.burn_in``).

Tutte le misure (corpo del testo, margini, larghezza delle righe) sono in proporzione al
fotogramma nella sua risoluzione originale. L'esportazione disegna sul fotogramma vero;
l'anteprima disegna sullo stesso fotogramma "virtuale" e lo porta nel rettangolo del video
sullo schermo con una trasformazione (traslazione + scala). Così a capo, posizione e
proporzioni sono identici: quello che si vede nell'editor è quello che si esporta.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

import platform_support

BOX_ALPHA = 170             # riquadro dietro il testo: nero semitrasparente


@dataclass(frozen=True)
class SubtitleStyle:
    font_px: int
    bottom_margin: int    # dal fondo dell'immagine al riquadro
    max_text_w: int       # larghezza massima di una riga
    pad_h: int
    pad_v: int


def style_for(width: int, height: int) -> SubtitleStyle:
    """Stile in proporzione al fotogramma. Nei video verticali (reel) i sottotitoli stanno
    più in alto, sopra i pulsanti e le didascalie dei social."""
    short = min(width, height)
    font_px = max(14, round(short * 0.05))
    vertical = height > width
    bottom = round(height * (0.20 if vertical else 0.07))
    return SubtitleStyle(font_px=font_px, bottom_margin=bottom,
                         max_text_w=round(width * (0.84 if vertical else 0.80)),
                         pad_h=max(6, round(font_px * 0.4)),
                         pad_v=max(3, round(font_px * 0.18)))


def wrap_lines(text: str, fm: QFontMetricsF, max_w: float) -> List[str]:
    """Righe del sottotitolo (gli a capo del testo restano; le righe troppo lunghe vanno a
    capo tra le parole)."""
    lines: List[str] = []
    for raw in text.splitlines():
        current = ""
        for word in raw.split():
            test = f"{current} {word}".strip()
            if not current or fm.horizontalAdvance(test) <= max_w:
                current = test
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def subtitle_font(style: SubtitleStyle) -> QFont:
    font = QFont(platform_support.ui_font_family())
    font.setPixelSize(style.font_px)
    font.setWeight(QFont.DemiBold)
    return font


def paint_subtitle(painter: QPainter, text: str, width: int, height: int) -> None:
    """Disegna ``text`` in basso al centro di un fotogramma ``width``×``height`` che parte
    dall'origine del ``painter``. Lo stato del painter resta com'era."""
    style = style_for(width, height)
    font = subtitle_font(style)
    fm = QFontMetricsF(font)
    lines = wrap_lines(text, fm, style.max_text_w - 2 * style.pad_h)
    if not lines:
        return
    line_h = fm.height()
    box_w = max(fm.horizontalAdvance(line) for line in lines) + 2 * style.pad_h
    box_h = line_h * len(lines) + 2 * style.pad_v
    box = QRectF((width - box_w) / 2, height - style.bottom_margin - box_h, box_w, box_h)

    painter.save()
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, BOX_ALPHA))
        painter.drawRoundedRect(box, style.pad_v, style.pad_v)
        painter.setFont(font)
        painter.setPen(QColor(Qt.white))
        for i, line in enumerate(lines):
            x = (width - fm.horizontalAdvance(line)) / 2
            y = box.top() + style.pad_v + fm.ascent() + i * line_h
            painter.drawText(round(x), round(y), line)
    finally:
        painter.restore()


def render_subtitle(text: str, width: int, height: int) -> QImage:
    """Fotogramma trasparente ``width``×``height`` con il sottotitolo in basso al centro."""
    img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    try:
        paint_subtitle(p, text, width, height)
    finally:
        p.end()
    return img


def video_rect(view_w: float, view_h: float, frame_w: float, frame_h: float) -> QRectF:
    """Rettangolo occupato dal video in una vista ``view_w``×``view_h``: proporzioni del
    fotogramma mantenute, centrato (bande nere sopra/sotto o ai lati). Con dimensioni non
    valide è tutta la vista."""
    if view_w <= 0 or view_h <= 0 or frame_w <= 0 or frame_h <= 0:
        return QRectF(0, 0, max(0.0, view_w), max(0.0, view_h))
    scale = min(view_w / frame_w, view_h / frame_h)
    w, h = frame_w * scale, frame_h * scale
    return QRectF((view_w - w) / 2, (view_h - h) / 2, w, h)


def paint_on_view(painter: QPainter, text: str, view_w: float, view_h: float,
                  frame_size: Tuple[int, int]) -> None:
    """Anteprima: disegna ``text`` come nel video esportato, dentro il rettangolo del video
    di una vista ``view_w``×``view_h``. ``frame_size`` è la risoluzione originale del video
    (come si vede, rotazione applicata); se non è nota si usa la vista stessa."""
    frame_w, frame_h = frame_size
    if frame_w <= 0 or frame_h <= 0:
        frame_w, frame_h = round(view_w), round(view_h)
    if frame_w <= 0 or frame_h <= 0:
        return
    rect = video_rect(view_w, view_h, frame_w, frame_h)
    painter.save()
    try:
        painter.translate(rect.topLeft())
        painter.scale(rect.width() / frame_w, rect.height() / frame_h)
        paint_subtitle(painter, text, frame_w, frame_h)
    finally:
        painter.restore()
