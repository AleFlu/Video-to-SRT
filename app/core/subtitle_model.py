"""
subtitle_model.py — Modello dati per un sottotitolo.

In Step 1 è usato solo come contenitore dopo la trascrizione.
In Step 2 diventerà la base del QAbstractTableModel per l'editor.
"""

from __future__ import annotations
from dataclasses import dataclass, field, replace
from typing import Dict, List, Tuple

# Parola con i suoi tempi: (inizio, fine, testo), secondi assoluti nel media
WordTiming = Tuple[float, float, str]


def is_unedited(text: str, asr_text: str) -> bool:
    """True se il testo è ancora quello della trascrizione (a meno degli spazi)."""
    return bool(asr_text) and " ".join(text.split()) == " ".join(asr_text.split())


def parse_speakers(value) -> Tuple[str, ...]:
    """Voci di un sottotitolo da JSON: lista di codici (stringhe o numeri) → tupla di
    stringhe; qualsiasi altra cosa → ()."""
    if not isinstance(value, (list, tuple)):
        return ()
    out = []
    for v in value:
        if isinstance(v, bool) or not isinstance(v, (str, int)):
            return ()
        code = str(v).strip()
        if not code:
            return ()
        out.append(code)
    return tuple(out)


@dataclass
class Subtitle:
    """Un singolo sottotitolo con tempi in secondi."""
    start: float
    end: float
    text: str
    # Metadati opzionali dal motore di trascrizione
    confidence: float = 1.0
    # Testo scritto da Whisper e sue parole incerte (``core.spelling``): le parole incerte
    # si evidenziano finché ``text`` è ancora ``asr_text``; le parole di ``asr_text`` non
    # sono segnalate dal controllo ortografico. Vuoti per sottotitoli importati.
    asr_text: str = ""
    uncertain: Tuple[str, ...] = ()
    # Parole con i tempi della trascrizione (evidenziazione nei reel, personaggi nei film).
    # Si leggono con ``core.word_timing.word_spans``, che le riallinea al testo e ai tempi
    # attuali; vuoto per sottotitoli importati o creati a mano.
    words: Tuple[WordTiming, ...] = ()
    # Chi parla (``core.diarization``): una voce, oppure una per riga in un dialogo
    # ("- …\n- …"). Vuoto = non noto. Le voci sono codici ("1", "2"…); i nomi sono in
    # ``SubtitleProject.speaker_names``.
    speakers: Tuple[str, ...] = ()
    # Sottotitolo tradotto (``translated``): testo, parole con i tempi e parole incerte
    # della trascrizione nella lingua originale. Vuoti se non è tradotto.
    source_text: str = ""
    source_words: Tuple[WordTiming, ...] = ()
    source_uncertain: Tuple[str, ...] = ()

    @property
    def unedited(self) -> bool:
        """True se il testo è ancora quello scritto da Whisper."""
        return is_unedited(self.text, self.asr_text)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict:
        d = {"start": self.start, "end": self.end, "text": self.text}
        if self.confidence != 1.0:
            d["confidence"] = self.confidence
        if self.asr_text:
            d["asr_text"] = self.asr_text
        if self.uncertain:
            d["uncertain"] = list(self.uncertain)
        if self.words:
            d["words"] = [[round(a, 3), round(b, 3), t] for a, b, t in self.words]
        if self.speakers:
            d["speakers"] = list(self.speakers)
        if self.source_text:
            d["source_text"] = self.source_text
        if self.source_words:
            d["source_words"] = [[round(a, 3), round(b, 3), t] for a, b, t in self.source_words]
        if self.source_uncertain:
            d["source_uncertain"] = list(self.source_uncertain)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Subtitle":
        """Crea un Subtitle da un dict; `start`/`end` sono obbligatori."""
        for key in ("start", "end"):
            if key not in d:
                raise ValueError(f"Campo obbligatorio mancante: '{key}'")
        try:
            start = float(d["start"])
            end = float(d["end"])
        except (TypeError, ValueError) as e:
            raise ValueError(f"Tempo non numerico: {e}") from e
        raw_text = d.get("text")
        text = "" if raw_text is None else str(raw_text).strip()
        try:
            confidence = float(d.get("confidence", 1.0))
        except (TypeError, ValueError):
            confidence = 1.0
        raw_asr = d.get("asr_text")
        asr_text = raw_asr.strip() if isinstance(raw_asr, str) else ""
        raw_source = d.get("source_text")
        return cls(start=start, end=end, text=text, confidence=confidence,
                   asr_text=asr_text, uncertain=_parse_strings(d.get("uncertain")),
                   words=_parse_words(d.get("words")),
                   speakers=parse_speakers(d.get("speakers")),
                   source_text=raw_source.strip() if isinstance(raw_source, str) else "",
                   source_words=_parse_words(d.get("source_words")),
                   source_uncertain=_parse_strings(d.get("source_uncertain")))


def translated(sub: Subtitle, text: str) -> Subtitle:
    """Copia di ``sub`` con il testo tradotto: tempi e voci restano, la trascrizione
    (testo, parole, incerte) passa nei campi ``source_*``. Un sottotitolo già tradotto
    tiene l'originale che ha: si ritraduce sempre dalla lingua del video."""
    return replace(sub, text=text,
                   source_text=sub.source_text or sub.text,
                   source_words=sub.source_words or sub.words,
                   source_uncertain=sub.source_uncertain or sub.uncertain,
                   asr_text="", uncertain=(), words=())


def _parse_strings(raw) -> Tuple[str, ...]:
    """Lista di parole da JSON; le voci non stringa si scartano."""
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(str(w) for w in raw if isinstance(w, str))


def _parse_words(raw) -> Tuple[WordTiming, ...]:
    """Parole da ``[[inizio, fine, testo], ...]``; le voci non valide si scartano."""
    if not isinstance(raw, (list, tuple)):
        return ()
    out = []
    for item in raw:
        try:
            a, b, t = item
            a, b = float(a), float(b)
        except (TypeError, ValueError):
            continue
        if isinstance(t, str) and t.strip() and b >= a:
            out.append((a, b, t.strip()))
    return tuple(out)


@dataclass
class SubtitleProject:
    """Stato del progetto corrente: file sorgente + lista sottotitoli."""
    source_path: str = ""
    subtitles: List[Subtitle] = field(default_factory=list)
    modified: bool = False
    # Stile dei sottotitoli sul video (chiave di ``core.subtitle_render.CAPTION_STYLES``;
    # vuoto = predefinito): anteprima ed esportazione del video
    caption_style: str = ""
    # Nomi dati dall'utente alle voci: {"1": "Nico", "2": "Ema"}
    speaker_names: Dict[str, str] = field(default_factory=dict)
    # Come è stato trascritto: formato ("film", "reel", "dinamico") e voci scelte ("off",
    # "auto", "2"…). Vuoti = non noto (SRT importato, progetto vecchio)
    subtitle_format: str = ""
    speakers_setting: str = ""
    # Lingua del video ("en"…, nota dopo la trascrizione; vuota per un SRT importato) e,
    # se tradotto, lingua dei sottotitoli ("it") e modello usato (vuoti = non tradotto)
    source_language: str = ""
    target_language: str = ""
    translation_model: str = ""

    def __post_init__(self):
        # source_path è sempre una stringa (mai None)
        if self.source_path is None:
            self.source_path = ""

    def clear(self):
        self.source_path = ""
        self.subtitles = []
        self.modified = False
        self.caption_style = ""
        self.speaker_names = {}
        self.subtitle_format = ""
        self.speakers_setting = ""
        self.source_language = ""
        self.target_language = ""
        self.translation_model = ""

    def is_translated(self) -> bool:
        """True se almeno un sottotitolo porta il testo originale (progetto tradotto)."""
        return any(s.source_text for s in self.subtitles)

    def speaker_label(self, code: str) -> str:
        """Nome della voce ``code`` ("Persona 1" se non ne ha uno)."""
        return self.speaker_names.get(code) or f"Persona {code}"

    def speakers_used(self) -> List[str]:
        """Voci presenti nei sottotitoli, in ordine di codice."""
        found = {c for s in self.subtitles for c in s.speakers}
        return sorted(found, key=lambda c: (len(c), c))

    def load_from_segments(self, segments: list, source_path: str):
        """Carica i sottotitoli dai segmenti prodotti da engine.transcribe()."""
        self.source_path = source_path or ""
        self.subtitles = [Subtitle.from_dict(s) for s in segments]
        self.modified = False
