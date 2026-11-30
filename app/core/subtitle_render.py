"""
subtitle_render.py — Disegno dei sottotitoli sopra il video: uno solo per l'anteprima
dell'editor e per il video esportato con i sottotitoli impressi (``core.burn_in``).

Tutte le misure (corpo del testo, margini, larghezza delle righe) sono in proporzione al
fotogramma nella sua risoluzione originale. L'esportazione disegna sul fotogramma vero;
l'anteprima disegna sullo stesso fotogramma "virtuale" e lo porta nel rettangolo del video
sullo schermo con una trasformazione (traslazione + scala). Così a capo, posizione e
proporzioni sono identici: quello che si vede nell'editor è quello che si esporta.

L'aspetto viene da uno degli stili pronti (``CAPTION_STYLES``): riquadro scuro o testo
bordato, corpo, peso, maiuscole e, per i reel, la parola che si sta dicendo evidenziata
(servono i tempi delle parole, ``core.word_timing.word_spans``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen

import platform_support

BOX_ALPHA = 170             # riquadro dietro il testo: nero semitrasparente
HIGHLIGHT_COLOR = (255, 214, 10)   # parola evidenziata: giallo


# ── Stili ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CaptionStyle:
    """Aspetto dei sottotitoli sul video (uguale in anteprima ed esportazione)."""

    key: str
    label: str
    font_scale: float = 0.05     # corpo del testo = lato corto del fotogramma × font_scale
    weight: int = 600            # peso del font (QFont: 600 semi-grassetto, 700 grassetto…)
    box: bool = True             # riquadro scuro dietro il testo
    outline: float = 0.0         # contorno nero del testo, frazione del corpo (0 = niente)
    uppercase: bool = False
    highlight: bool = False      # parola che si sta dicendo in giallo


CAPTION_STYLES: Dict[str, CaptionStyle] = {s.key: s for s in (
    CaptionStyle("classico", "Classico — riquadro scuro"),
    CaptionStyle("grande", "Grande — riquadro scuro", font_scale=0.065, weight=700),
    CaptionStyle("contorno", "Contorno — testo bordato", font_scale=0.065, weight=800,
                 box=False, outline=0.14),
    CaptionStyle("evidenza", "Parola evidenziata — maiuscolo", font_scale=0.07, weight=900,
                 box=False, outline=0.14, uppercase=True, highlight=True),
)}
DEFAULT_STYLE = "classico"


def default_caption_style(subtitle_format: str) -> str:
    """Stile di partenza di un progetto nuovo: parola evidenziata per i reel (normali e
    dinamici), classico per film e TV."""
    return "evidenza" if subtitle_format in ("reel", "dinamico") else DEFAULT_STYLE


def caption_style(key: Optional[str]) -> CaptionStyle:
    """Stile con questa chiave; quello predefinito se la chiave non esiste."""
    return CAPTION_STYLES.get(key or "", CAPTION_STYLES[DEFAULT_STYLE])


@dataclass(frozen=True)
class SubtitleStyle:
    font_px: int
    bottom_margin: int    # dal fondo dell'immagine al riquadro
    max_text_w: int       # larghezza massima di una riga
    pad_h: int
    pad_v: int


def style_for(width: int, height: int,
              caption: Optional[CaptionStyle] = None) -> SubtitleStyle:
    """Misure in proporzione al fotogramma. Nei video verticali (reel) i sottotitoli stanno
    più in alto, sopra i pulsanti e le didascalie dei social."""
    caption = caption or CAPTION_STYLES[DEFAULT_STYLE]
    short = min(width, height)
    font_px = max(14, round(short * caption.font_scale))
    vertical = height > width
    bottom = round(height * (0.20 if vertical else 0.07))
    return SubtitleStyle(font_px=font_px, bottom_margin=bottom,
                         max_text_w=round(width * (0.84 if vertical else 0.80)),
                         pad_h=max(6, round(font_px * 0.4)),
                         pad_v=max(3, round(font_px * 0.18)))


# ── Testo ─────────────────────────────────────────────────────────────────────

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


def subtitle_font(style: SubtitleStyle, caption: Optional[CaptionStyle] = None) -> QFont:
    caption = caption or CAPTION_STYLES[DEFAULT_STYLE]
    font = QFont(platform_support.ui_font_family())
    font.setPixelSize(style.font_px)
    font.setWeight(QFont.Weight(caption.weight))
    return font


def display_text(text: str, caption: CaptionStyle) -> str:
    return text.upper() if caption.uppercase else text


# ── Disegno ───────────────────────────────────────────────────────────────────

def paint_subtitle(painter: QPainter, text: str, width: int, height: int,
                   caption: Optional[CaptionStyle] = None, active: int = -1) -> None:
    """Disegna ``text`` in basso al centro di un fotogramma ``width``×``height`` che parte
    dall'origine del ``painter``. ``active`` è l'indice (tra le parole del testo) della
    parola da evidenziare negli stili che lo prevedono; -1 = nessuna. Lo stato del
    painter resta com'era."""
    caption = caption or CAPTION_STYLES[DEFAULT_STYLE]
    style = style_for(width, height, caption)
    font = subtitle_font(style, caption)
    fm = QFontMetricsF(font)
    lines = wrap_lines(display_text(text, caption), fm, style.max_text_w - 2 * style.pad_h)
    if not lines:
        return
    line_h = fm.height()
    box_w = max(fm.horizontalAdvance(line) for line in lines) + 2 * style.pad_h
    box_h = line_h * len(lines) + 2 * style.pad_v
    box = QRectF((width - box_w) / 2, height - style.bottom_margin - box_h, box_w, box_h)
    highlight = active if caption.highlight else -1

    painter.save()
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        if caption.box:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, BOX_ALPHA))
            painter.drawRoundedRect(box, style.pad_v, style.pad_v)
        painter.setFont(font)
        word = 0
        for i, line in enumerate(lines):
            x = round((width - fm.horizontalAdvance(line)) / 2)
            y = round(box.top() + style.pad_v + fm.ascent() + i * line_h)
            tokens = line.split(" ")
            if caption.outline <= 0 and not (0 <= highlight - word < len(tokens)):
                painter.setPen(QColor(Qt.white))
                painter.drawText(x, y, line)
            else:
                _draw_tokens(painter, tokens, x, y, font, fm, caption, style,
                             highlight - word)
            word += len(tokens)
    finally:
        painter.restore()


def _draw_tokens(painter: QPainter, tokens: Sequence[str], x: float, y: float, font: QFont,
                 fm: QFontMetricsF, caption: CaptionStyle, style: SubtitleStyle,
                 active: int) -> None:
    """Una riga parola per parola: contorno (se lo stile lo vuole) e colore della parola
    evidenziata."""
    pen_w = caption.outline * style.font_px
    for k, tok in enumerate(tokens):
        left = x + (fm.horizontalAdvance(" ".join(tokens[:k]) + " ") if k else 0.0)
        color = QColor(*HIGHLIGHT_COLOR) if k == active else QColor(Qt.white)
        if pen_w > 0:
            path = QPainterPath()
            path.addText(QPointF(left, y), font, tok)
            painter.strokePath(path, QPen(QColor(0, 0, 0), pen_w, Qt.SolidLine, Qt.RoundCap,
                                          Qt.RoundJoin))
            painter.fillPath(path, color)
        else:
            painter.setPen(color)
            painter.drawText(QPointF(left, y), tok)


def render_subtitle(text: str, width: int, height: int,
                    caption: Optional[CaptionStyle] = None, active: int = -1) -> QImage:
    """Fotogramma trasparente ``width``×``height`` con il sottotitolo in basso al centro."""
    img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    try:
        paint_subtitle(p, text, width, height, caption, active)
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
                  frame_size: Tuple[int, int], caption: Optional[CaptionStyle] = None,
                  active: int = -1) -> None:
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
        paint_subtitle(painter, text, frame_w, frame_h, caption, active)
    finally:
        painter.restore()
